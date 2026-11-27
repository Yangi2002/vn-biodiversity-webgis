"""Conservative evidence checks; these are not scientific truth judgments."""

from collections import Counter
import re

from biodiversity_ai.assistant.entity_matching import normalize, mentions

GUARD_VERSION = "evidence-guard-v4"

# Structural/pronominal words alone do not convey a fact. This deliberately
# does not impose a minimum length: "VU", "Có độc", "70 mm" can be useful.
_EMPTY_CONTENT_WORDS = frozenset("""
loài này đó nó chúng đây kia có là và của được ở trong về các những một
thông tin tình trạng biện pháp đặc điểm như trên nêu nói đến thuộc
""".split())


def informative_answer(answer, evidence=()):
    """Reject empty/formulaic text, not a semantic completeness judgment."""
    claim = re.sub(r"\[\d+\]", "", normalize(answer))
    words = re.findall(r"\w+", claim)
    if not any(w not in _EMPTY_CONTENT_WORDS for w in words):
        return False
    bare = " ".join(words)
    names = {" ".join(re.findall(r"\w+", normalize(evidence_name(e))))
             for e in evidence if e.get("title")}
    return bare not in names


def _source_contains_claim(source, claim):
    # Word boundaries prevent, for example, matching 70 mm inside 170 mm.
    for match in re.finditer(r"(?<!\w)" + re.escape(claim) + r"(?!\w)", source):
        preceding = re.split(r"[.!?;\n]", source[:match.start()])[-1]
        preceding_words = re.findall(r"\w+", preceding)[-3:]
        # Dropping the source's negation must not turn "không có độc" into "có độc".
        if any(w in {"không", "chưa", "chẳng", "đừng"} for w in preceding_words):
            continue
        return True
    return False


def question_section(question):
    text = normalize(question)
    for pattern, section in [
        (r"phân bố|ở đâu", "distribution"),
        (r"nhận dạng|đặc điểm", "identification"),
        (r"bảo tồn|nguy cấp", "conservation"),
        (r"sinh học|sinh thái", "biology_ecology"),
        (r"giá trị|công dụng|sử dụng", "value_and_use"),
        (r"tổng quan|mô tả", "description"),
    ]:
        if re.search(pattern, text):
            return section
    return None


def evidence_name(item):
    title = item["title"]
    return title.rsplit(" - ", 1)[0].strip()


def resolve_from_names(question, history, catalog):
    """Use only query/history and corpus names, never gold entity_ids or intent."""
    queries = [question, *(t["content"] for t in reversed(history) if t["role"] == "user")]
    for query in queries:
        # Remove the requested facet before name matching: "Công" is also a plant
        # name and must not be inferred from the phrase "công dụng".
        query = normalize(query)
        query = re.sub(r"^trích nguyên văn một câu trả lời từ nguồn cho yêu cầu:\s*", "", query)
        subject = None
        for pattern in [r"(.+?)\s+phân bố ở đâu[?.]*", r"(.+?)\s+có đặc điểm nhận dạng.*",
                        r"hãy mô tả tổng quan về\s+(.+?)[.]*",
                        r"sinh học và sinh thái của\s+(.+?)\s+có gì đáng chú ý[?.]*",
                        r"tình trạng và biện pháp bảo tồn\s+(.+?)\s+là gì[?.]*",
                        r"(.+?)\s+có giá trị(?: hoặc công dụng)?\s+gì[?.]*",
                        r"chuyển sang\s+(.+?)[.!?]*", r"cho tôi thông tin về\s+(.+?)[.!?]*",
                        r"về\s+([^:]+):.*"]:
            match = re.fullmatch(pattern, query)
            if match:
                subject = match.group(1).strip()
                break
        if subject is not None and subject not in {"nó", "loài này", "loài đó", "chúng", "chúng nó"}:
            # Short Vietnamese names such as Dà, Nụ, Vả are legitimate when
            # explicitly named. Do not relax the general alias matcher: "công
            # dụng" must not become a request for the species Công.
            exact = sorted({entity for name, entity in catalog if normalize(name) == subject})
            if exact:
                return exact
            query = subject
            matches = [(name, entity) for name, entity in catalog if mentions(query, name)]
            if not matches:
                # An explicit new entity must not inherit an old entity from history.
                return []
        elif subject is not None:
            continue
        matches = [(name, entity) for name, entity in catalog if mentions(query, name)]
        if matches:
            # Discard a short alias only when contained in a longer matched name.
            return sorted({entity for name, entity in matches if not any(
                len(normalize(other)) > len(normalize(name)) and mentions(other, name)
                for other, _ in matches)})
    return []


def banned_ngram_tokens(generated, size=4):
    if size < 1 or len(generated) < size - 1:
        return set()
    prefix = tuple(generated[-(size - 1):]) if size > 1 else ()
    return {generated[i + size - 1] for i in range(len(generated) - size + 1)
            if tuple(generated[i:i + size - 1]) == prefix}


def repetition_detected(text):
    words = re.findall(r"\w+", normalize(text))
    return max(Counter(tuple(words[i:i + 4]) for i in range(len(words) - 3)).values(), default=0) >= 3


def lexical_support(answer, evidence):
    """Require each cited sentence to occur in its cited source; paraphrases may fail."""
    from biodiversity_ai.llm.instruction_data import CITATION
    sources = {str(e["number"]): normalize(e["content"]) for e in evidence}
    cites = set(CITATION.findall(answer))
    if not cites or cites - sources.keys():
        return False
    # Citation commonly follows a full stop: bind it to the preceding sentence.
    text = re.sub(r"([.!?])\s+(\[\d+\])", r"\2\1", answer)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    for sentence in sentences:
        numbers = CITATION.findall(sentence) or (list(cites) if len(cites) == 1 else [])
        claim = normalize(CITATION.sub("", sentence)).strip(" .!?")
        claim = re.sub(r"^(?:tình trạng|biện pháp)\s*:\s*", "", claim)
        if not claim or not numbers or not any(_source_contains_claim(sources.get(n, ""), claim) for n in numbers):
            return False
    return bool(sentences)


def output_diagnostics(answer, evidence, question=None, history=()):
    from biodiversity_ai.llm.instruction_data import REFUSAL
    repeated = repetition_detected(answer)
    selected = evidence
    entity_resolved = True
    if question is not None:
        catalog = {(evidence_name(e), normalize(evidence_name(e))) for e in evidence}
        resolved = resolve_from_names(question, history, catalog)
        section = question_section(question)
        selected = [e for e in evidence if len(resolved) == 1
                    and normalize(evidence_name(e)) == resolved[0]
                    and section and e["title"].rsplit(" - ", 1)[-1] == section]
        entity_resolved = bool(selected)
    supported = lexical_support(answer, selected)
    informative = informative_answer(answer, selected)
    if not evidence:
        reason = "no_evidence"
    elif not entity_resolved:
        reason = "entity_or_section_unresolved"
    elif repeated:
        reason = "repetition"
    elif not informative:
        reason = "uninformative_answer"
    elif not supported:
        reason = "not_lexically_verified"
    else:
        reason = None
    return {"guard_version": GUARD_VERSION, "repetition_detected": repeated,
            "lexically_supported": supported, "informative_answer": informative,
            "guarded_answer": REFUSAL if reason else answer, "guard_reason": reason,
            "guard_is_model_output": reason is None}
