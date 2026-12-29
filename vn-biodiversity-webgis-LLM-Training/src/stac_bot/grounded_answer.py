"""Use model output only when complete cited claims are supported by its actual prompt."""
import re


_CLAIM = re.compile(r'\s*(.+?[.!?])\s+\[(\d+)\]', re.S)
PROMPT_STYLE = 'grounded_assistant_v1'
GENERATION_BUDGET = 160


def render_grounded_prompt(question, evidence):
    heading = {'environment': 'Số liệu theo vùng và kỳ', 'occurrence': 'Ghi nhận',
               'species': 'Hồ sơ loài', 'conservation': 'Bảo tồn', 'missing': 'Tình trạng dữ liệu'}
    source = '\n'.join(
        f"[{row['number']}] {heading.get(row.get('group'), 'Tài liệu')}: {row['content']}"
        for row in evidence
    )
    return ('Trả lời câu hỏi bằng câu đầy đủ. Mỗi câu có [số nguồn] ở cuối. '
            'Giữ nguyên tên loài, số liệu, đơn vị, vùng và kỳ. '
            'Số bản ghi là số lần báo cáo, số đo áp dụng cho vùng ghi trong nguồn. '
            'Nếu nguồn ghi thiếu, giữ nguyên trạng thái thiếu. Dừng sau khi đủ ý.\n'
            f'Câu hỏi: {question}\nNguồn:\n{source}\nTrả lời:')


def _normalize(text):
    return ' '.join(text.casefold().split()).rstrip('.!?')


def profile_documents(question, documents, tokenizer):
    """Keep the same short, auditable species fields in serving and SFT."""
    from .context import priority

    order = ('identity', 'dac_diem_nhan_dang', 'identification', 'sinh_hoc_sinh_thai',
             'biological_ecology', 'habitat', 'phan_bo', 'distribution_vietnam')
    selected = []
    used = set()
    candidates = sorted(documents, key=lambda doc: -priority(question, doc))
    for field in order:
        for doc in candidates:
            key = doc.get('source_field') or doc['document_id'].rsplit(':', 1)[-1]
            family = {'identification': 'dac_diem_nhan_dang', 'biological_ecology': 'sinh_hoc_sinh_thai',
                      'habitat': 'sinh_hoc_sinh_thai', 'distribution_vietnam': 'phan_bo'}.get(field, field)
            if key != field or family in used:
                continue
            original = doc['content']
            identity = re.fullmatch(r'Tên Việt Nam: (.+); tên khoa học: (.+)\.', original)
            if identity:
                sentence = f'{identity[1]} có tên khoa học là {identity[2]}.'
            else:
                sentence = next((s.strip() for s in re.split(r'(?<=[.!?])\s+(?=[^\d])', original)
                                 if s.endswith(('.', '!', '?')) and 7 <= len(tokenizer.encode(s).ids) <= 64), None)
            if sentence:
                selected.append({**doc, 'source_field': family, 'content': sentence, 'original_content': original})
                used.add(family)
                break
        if len(selected) == 3:
            break
    return selected


def validate_draft(draft, required_groups=(), min_sources=1, required_variables=(), required_sources=()):
    if draft.get('finish_reason') == 'token_limit':
        return 'incomplete_generation'
    evidence = {doc['number']: doc for doc in draft.get('sources', [])}
    remaining = draft.get('answer', '').strip()
    seen = set()
    covered = set()
    cited = set()
    source_ids = set()
    variables = set()
    while remaining:
        claim = _CLAIM.match(remaining)
        if not claim:
            return 'missing_or_incomplete_cited_claim'
        sentence, number = claim.groups()
        if re.search(r'\[\d+\]',sentence):
            return 'embedded_source_marker'
        doc = evidence.get(int(number))
        text = _normalize(sentence)
        if len(re.findall(r'\w+', text)) < 4 or text in seen or re.search(r'\b(\w+(?: \w+){0,5})(?: \1){2,}\b',text):
            return 'fragment_or_repetition'
        if not doc or not supports_claim(doc['content'], text):
            return 'claim_not_supported_by_cited_evidence'
        covered.add(doc.get('group'))
        cited.add(int(number))
        source_ids.add(doc.get('document_id'))
        variables.add(doc.get('variable_key'))
        seen.add(text)
        remaining = remaining[claim.end():].strip()
    if not seen:
        return 'empty_generation'
    if not set(required_groups) <= covered:
        return 'missing_requested_evidence_group'
    if len(cited) < min_sources:
        return 'incomplete_source_coverage'
    if not set(required_variables) <= variables:
        return 'missing_requested_measurement'
    if not set(required_sources) <= source_ids:
        return 'missing_requested_source'
    return None


def supports_claim(content, normalized_claim):
    """Match whole source sentences so a copied fragment cannot drop its qualifier."""
    # A citation may cover multiple consecutive sentences from the same source.
    source = ' '.join(content.casefold().split())
    return bool(re.search(r'(?:^|(?<=[.!?]) )' + re.escape(normalized_claim)
                          + r'(?:[.!?]+(?= |$)|$)', source))


def generate_with_evidence(generator, question, documents, fallback, *, required_groups=(), min_sources=1,
                           required_variables=(), required_sources=()):
    if not documents:
        return fallback
    draft = generator.answer(question, documents, budget=GENERATION_BUDGET, prompt_style=PROMPT_STYLE)
    reason = validate_draft(draft, required_groups, min_sources, required_variables, required_sources)
    diagnostics = {**fallback.get('answer_diagnostics', {}), 'native_attempted': True,
                   'native_validation': reason or 'cited_claims_verified',
                   'native_prompt_tokens': draft.get('prompt_tokens', 0),
                   'native_finish_reason': draft.get('finish_reason'),
                   'native_source_ids': [d.get('document_id') for d in draft.get('sources', [])]}
    if reason:
        return {**fallback, 'model_inference_executed': bool(draft.get('prompt_tokens')),
                'answer_diagnostics': diagnostics}
    return {**fallback, **draft, 'answer_origin': 'native_model', 'raw_answer': draft['answer'],
            'model_inference_executed': True, 'groundedness_verified': True,
            'answer_diagnostics': diagnostics}
