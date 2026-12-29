"""Trainable source selection and abstention over native Transformer features."""

import re

import torch
from torch import nn

from .assistant_context import environmental_intent
from .context import FIELD_TERMS, priority
from .grounded_answer import validate_draft
from .source_choice import choice_features, cited_selection

VERSION = 'stac-evidence-reader-v2'
REFUSAL = 'Không đủ bằng chứng để trả lời.'
_DATE = re.compile(r'\b\d{4}-\d{2}-\d{2}\b')


def canonical_entity(value):
    return (value or '').removeprefix('species:')


def requested_fields(question):
    question = question.casefold()
    if re.search(r'giới thiệu|tổng quan|thông tin tổng thể', question):
        return set()
    fields = {field for field, terms in FIELD_TERMS.items() if any(term in question for term in terms)}
    if re.search(r'tên khoa học|tên việt nam', question):
        fields.add('identity')
    return fields


def reader_features(generator, requests):
    """Use question, candidate text and verified scope supplied at inference time."""
    features = choice_features([(question, docs) for question, _, docs in requests],
                               generator.model, generator.tokenizer, generator.device)
    outputs = []
    for vector, (question, entity, documents) in zip(features, requests, strict=True):
        variables = set(environmental_intent(question))
        dates = set(_DATE.findall(question))
        fields = requested_fields(question)
        attributes = []
        for doc in documents:
            owner = canonical_entity(doc.get('entity_id'))
            variable = doc.get('variable_key')
            field = doc.get('source_field') or doc['document_id'].rsplit(':', 1)[-1]
            measurement_dates = {record[key] for record in doc.get('measurement_records', ())
                                 for key in ('period_start', 'period_end') if record.get(key)}
            attributes.append([
                float(bool(entity and owner) and entity == owner),
                float(bool(entity and owner) and entity != owner),
                float(variable in variables),
                float(bool(variable and variables) and variable not in variables),
                float(bool(dates and measurement_dates) and dates <= measurement_dates),
                float(bool(dates and measurement_dates) and not dates <= measurement_dates),
                min(1.0, max(-1.0, priority(question, doc) / 100)),
                float(doc['group'] == 'species' and field in fields),
                float(doc['group'] == 'species' and bool(fields) and field not in fields),
            ])
        outputs.append(torch.cat((vector, torch.tensor(attributes, dtype=vector.dtype)), dim=-1))
    return outputs


class EvidenceReader(nn.Module):
    def __init__(self, hidden_size, threshold=0.5):
        super().__init__()
        self.threshold = threshold
        self.classifier = nn.Sequential(nn.Linear(2 * hidden_size + 11, 64), nn.GELU(), nn.Linear(64, 1))

    def forward(self, features):
        return self.classifier(features).squeeze(-1)

    def answer(self, generator, question, documents, *, entity_id=None):
        if not documents:
            return render_selection([])
        features, = reader_features(generator, [(question, canonical_entity(entity_id), documents)])
        return self.answer_from_features(documents, features)

    @torch.inference_mode()
    def answer_from_features(self, documents, features):
        decisions = self(features).sigmoid() >= self.threshold if documents else []
        selected = [doc for doc, keep in zip(documents, decisions, strict=True) if keep]
        return render_selection(selected)


def render_selection(documents):
    answer, sources = cited_selection(documents)
    if not sources:
        return {'status': 'insufficient_evidence', 'answer': REFUSAL, 'sources': [],
                'answer_origin': 'evidence_reader', 'finish_reason': 'no_relevant_evidence',
                'citation_numbers_valid': True}
    reason = validate_draft({'answer': answer, 'sources': sources})
    return {'status': 'generated' if reason is None else 'invalid_evidence', 'answer': answer,
            'sources': sources, 'answer_origin': 'evidence_reader', 'finish_reason': 'evidence_selection',
            'citation_numbers_valid': reason is None, 'groundedness_verified': reason is None,
            'validation_failure': reason}


def load_reader(path, generator):
    state = torch.load(path, map_location='cpu', weights_only=True)
    if (state['kind'] != VERSION or state['parent_sha256'] != generator.checkpoint_sha256
            or state['tokenizer_sha256'] != generator.tokenizer_sha256):
        raise ValueError('Evidence reader must use the checkpoint and tokenizer it was trained with')
    reader = EvidenceReader(generator.config.hidden_size, state['threshold'])
    reader.load_state_dict(state['model'])
    return reader.eval()


def reader_reply(generator, question, documents, fallback, *, entity_id=None,
                 required_groups=(), required_variables=(), required_sources=()):
    """Use learned selection inside an already resolved retrieval scope."""
    documents = [{**doc, 'entity_id': doc.get('entity_id') or entity_id}
                 for doc in documents if doc.get('group') and doc.get('document_id') and doc.get('content')]
    if not documents:
        return fallback
    draft = generator.evidence_reader.answer(generator, question, documents, entity_id=entity_id)
    reason = validate_draft(draft, required_groups=required_groups, required_variables=required_variables,
                            required_sources=required_sources)
    diagnostics = {**fallback.get('answer_diagnostics', {}), 'evidence_reader_attempted': True,
                   'evidence_reader_validation': reason or 'cited_claims_verified'}
    if reason:
        return {**fallback, 'model_inference_executed': True, 'answer_diagnostics': diagnostics}
    return {**fallback, **draft, 'model_inference_executed': True, 'raw_answer': None,
            'answer_diagnostics': diagnostics, 'details': []}
