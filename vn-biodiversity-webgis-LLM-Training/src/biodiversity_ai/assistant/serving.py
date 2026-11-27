"""Internal STAC inference service. No schema creation or indexing on startup."""

import hashlib
import json
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from biodiversity_ai.assistant.ingestion.postgres import PostgresSettings
from biodiversity_ai.assistant.retrieval import PgVectorCollection, PgVectorRetriever, PgVectorStore
from biodiversity_ai.llm import SentenceTransformerEmbedder
from biodiversity_ai.assistant.live_tools import ExternalSources, internal_count, evidence
from biodiversity_ai.assistant.occurrence_tools import wants_coordinates, species_occurrences
from biodiversity_ai.assistant.occurrence_maps import feature_collection, render_map


def web_url(value):
    if not isinstance(value, str):
        return None
    parsed = urlparse(value)
    return value if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username else None


class Question(BaseModel):
    history: list[str] = Field(default_factory=list, max_length=6)
    question: str = Field(min_length=1, max_length=2000)
    timeout_seconds: float = Field(default=540, ge=1, le=1800)


class Pipeline:
    def __init__(self):
        import torch
        from peft import PeftModel
        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

        release = Path(os.environ["STAC_RELEASE_DIR"])
        self.release = json.loads((release / "release.json").read_text(encoding="utf-8"))
        adapter = Path(os.environ["STAC_ADAPTER_DIR"])
        expected = self.release["adapter"]["weights_sha256"]
        with (adapter / "adapter_model.safetensors").open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != expected:
            raise ValueError("Adapter weights do not match the release")
        config = json.loads((adapter / "adapter_config.json").read_text(encoding="utf-8"))
        if config["base_model_name_or_path"] != self.release["base_model"]["training_checkpoint"]:
            raise ValueError("Adapter base checkpoint mismatch")
        self.tokenizer = AutoTokenizer.from_pretrained(adapter, local_files_only=True)
        # Require an explicit local base path; startup never downloads model weights.
        options = {"local_files_only": True}
        if os.getenv("STAC_DEVICE", "cpu") == "cuda":
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA requested but unavailable")
            options.update(device_map="auto", quantization_config=BitsAndBytesConfig(load_in_4bit=True))
        else:
            options.update(device_map="cpu", dtype=torch.float32)
        base = AutoModelForCausalLM.from_pretrained(os.environ["STAC_BASE_MODEL_DIR"], **options)
        self.model = PeftModel.from_pretrained(base, adapter, is_trainable=False).eval()
        embedder = SentenceTransformerEmbedder(os.environ["STAC_EMBEDDING_MODEL_DIR"])
        collection = PgVectorCollection(self.release["dataset"]["version"], "BAAI/bge-m3", 1024)
        self.retriever = PgVectorRetriever(
            PgVectorStore(PostgresSettings.from_env(), collection), embedder,
            partition=None if os.environ["STAC_CORPUS_PARTITION"] == "all" else os.environ["STAC_CORPUS_PARTITION"],
        )
        self.retriever.prioritize_entity = True
        self.lock = threading.Lock()
        self.external = ExternalSources()

    def answer(self, question, timeout_seconds=540, history=None):
        import torch

        if not self.lock.acquire(blocking=False):
            raise HTTPException(429, "Model is busy", headers={"Retry-After": "15"})
        deadline = time.monotonic() + timeout_seconds

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise HTTPException(504, "Inference time budget exceeded")
            return seconds

        try:
            current_question = question
            # Follow-ups reuse the last substantive user question, not an unrelated dense match.
            followup = re.search(r'^(cho\s+)?(tiếp|thêm|nói thêm|còn|nó|loài đó)', question.casefold())
            if followup:
                previous = next((q for q in reversed(history or []) if not re.search(r'^(cho\s+)?(tiếp|thêm|nói thêm|còn|nó|loài đó)', q.casefold())), None)
                if previous:
                    question = previous + '\nYêu cầu bổ sung: ' + question
                else:
                    question = 'Chưa xác định loài đang hỏi. ' + question
            statistic = internal_count(current_question)
            provider_status = []
            points = []
            map_html = None
            coordinate_request = wants_coordinates(current_question) and statistic is None
            direct_answer = None
            if statistic is not None:
                if statistic.document.source_name == 'Query policy':
                    direct_answer = statistic.document.content
                    hits = ()
                else:
                    hits = (statistic,)
            else:
                local_hits = self.retriever.search(question, limit=12)
                if coordinate_request:
                    points = species_occurrences(local_hits)
                    if points:
                        content = '\n'.join(
                            f"{p['latitude']}, {p['longitude']} — {p['location'] or 'Chưa có địa danh'}; "
                            f"GBIF {p['occurrence_id']}" for p in points[:10]
                        )
                        statistic = evidence('PostgreSQL / GBIF', 'Điểm ghi nhận của loài',
                            f'Tìm thấy {len(points)} điểm trong lượt truy vấn (giới hạn 200, không phải tổng phân bố). '
                            f'Tọa độ mẫu theo thứ tự vĩ độ, kinh độ:\n{content}', points[0]['source_url'])
                        hits = (statistic,)
                        if os.getenv('STAC_RENDER_MAPS', 'false').lower() == 'true':
                            try:
                                map_html = render_map(points)
                            except ImportError:
                                provider_status.append({'provider': 'folium', 'status': 'maps_extra_not_installed'})
                    else:
                        hits = ()
                        direct_answer = ('Chưa tìm thấy tọa độ occurrence hợp lệ được liên kết với loài này trong hệ thống. '
                                         'Không dùng tên tỉnh hoặc mô tả phân bố để suy ra tọa độ.')
                else:
                    external_hits, provider_status = self.external.search(question, local_hits)
                    hits = tuple(local_hits[:3]) + tuple(external_hits[:2]) + tuple(local_hits[3:])
                    if not local_hits:
                        direct_answer = ('Chưa xác định duy nhất loài trong dữ liệu đã lập chỉ mục. '
                                         'Anh vui lòng ghi tên loài đầy đủ hoặc tên khoa học; em sẽ không lấy thông tin loài khác thay thế.')
            remaining()
            selected = []
            system = ("Bạn là trợ lý tri thức đa dạng sinh học Việt Nam. Chỉ trả lời dựa trên bằng chứng, đúng loài và đúng khía cạnh được hỏi. "
                      "Với yêu cầu tổng quan, trình bày các mục nhận dạng, sinh cảnh, phân bố, bảo tồn khi có bằng chứng. "
                      "Thiếu thông tin thì nói rõ; metadata bài báo không chứng minh kết quả nghiên cứu. "
                      "Dẫn nguồn ngay sau mỗi ý bằng [1], [2]. Không sao chép phần điều hướng trang web.")

            def messages(items):
                context = "\n\n".join(
                    f"[{i}] {h.document.title}\nNguồn: {h.document.source_url or h.document.source_name}\nNội dung: {h.document.content}"
                    for i, h in enumerate(items, 1)
                )
                return [{"role": "system", "content": system},
                        {"role": "user", "content": f"Câu hỏi: {question}\n\nBằng chứng:\n{context}"}]

            for hit in hits:
                if hit.document.section == "references":
                    continue
                trial = selected + [hit]
                if len(self.tokenizer.apply_chat_template(messages(trial), add_generation_prompt=True)) <= 1800:
                    selected = trial
                if len(selected) == 5:
                    break
            sources = [{"number": i, "document_id": h.document.document_id,
                        "project_url": f"/species/{h.document.metadata['source_table']}/{h.document.metadata['species_id']}" if h.document.metadata.get('source_table') and h.document.metadata.get('species_id') else None,
                        "title": h.document.title, "url": web_url(h.document.source_url),
                        "source_name": h.document.source_name} for i, h in enumerate(selected, 1)]
            answer = "Không đủ bằng chứng để trả lời câu hỏi này."
            finish = "no_evidence"
            if direct_answer is not None:
                answer = direct_answer
                finish = 'clarification'
            elif statistic is not None:
                answer = statistic.document.content + ' [1]'
                finish = 'structured_query'
            elif selected:
                inputs = self.tokenizer.apply_chat_template(messages(selected), add_generation_prompt=True,
                    tokenize=True, return_dict=True, return_tensors="pt").to(self.model.device)
                with torch.inference_mode():
                    output = self.model.generate(**inputs, max_new_tokens=180, do_sample=False,
                        max_time=remaining(),
                        pad_token_id=self.tokenizer.eos_token_id)
                # Never present a time-budget-truncated answer as a completed response.
                remaining()
                generated = output[0, inputs["input_ids"].shape[-1]:]
                answer = self.tokenizer.decode(generated, skip_special_tokens=True).strip()
                finish = "eos" if generated[-1].item() == self.tokenizer.eos_token_id else "token_limit"
            numbers = {int(n) for n in re.findall(r"\[(\d+)\]", answer)}
            citations = [s for s in sources if s["number"] in numbers]
            media = []
            from biodiversity_ai.assistant.media_tools import project_media
            import psycopg
            try:
                media.extend(project_media(selected))
            except psycopg.Error:
                provider_status.append({"provider": "project_media", "status": "unavailable"})
            for number, hit in enumerate(selected, 1):
                if number not in numbers:
                    continue
                # Only explicit source media metadata; never infer URLs from generated text.
                for item in hit.document.metadata.get("media", []) or []:
                    if isinstance(item, dict) and web_url(item.get("url")) and item.get("type") in {"image", "video", "audio"}:
                        media.append({"url": item["url"], "type": item["type"], "source_number": number,
                                      "license": item.get("license"), "creator": item.get("creator")})
            return {"answer": answer, "sources": sources, "citations": citations, "media": media,
                    "occurrences": points, "map_geojson": feature_collection(points),
                    "map_html": map_html,
                    "statistics": statistic.document.metadata.get('statistics') if statistic else None,
                    "chart": statistic.document.metadata.get('chart') if statistic else None,
                    "details": [{"title": h.document.title, "content": h.document.content, "source_number": i} for i, h in enumerate(selected, 1)],
                    "status": "generated" if selected else "insufficient_evidence",
                    "finish_reason": finish, "citation_numbers_valid": numbers.issubset(set(range(1, len(sources)+1))),
                    "model_version": self.release["release_version"], "model_id": self.release["model_id"],
                    "retrieval_profile": "entity_filtered_dense", "request_id": str(uuid4()),
                    "retrieval_diagnostics": {"partition": os.environ["STAC_CORPUS_PARTITION"],
                        "provider_status": provider_status,
                        "candidates": len(hits), "selected": len(selected),
                        "document_ids": [h.document.document_id for h in selected]}}
        finally:
            self.lock.release()


@asynccontextmanager
async def lifespan(app):
    if len(os.environ.get("STAC_INTERNAL_KEY", "")) < 32:
        raise ValueError("STAC_INTERNAL_KEY must have at least 32 characters")
    app.state.pipeline = Pipeline()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.post("/internal/answer")
def answer(body: Question, x_stac_key: str = Header(default="")):
    if not secrets.compare_digest(x_stac_key, os.environ["STAC_INTERNAL_KEY"]):
        raise HTTPException(401, "Unauthorized")
    if not body.question.strip():
        raise HTTPException(422, "Question cannot be blank")
    if any(len(q) > 2000 for q in body.history):
        raise HTTPException(422, "History item too long")
    return app.state.pipeline.answer(body.question.strip(), body.timeout_seconds, body.history)
