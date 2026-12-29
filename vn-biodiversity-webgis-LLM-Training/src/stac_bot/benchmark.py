"""Measure retrieval with explicitly reviewed query-to-document labels."""
from .train import rows


def evaluate_retrieval(path,search,*,limit=10):
    cases=list(rows(path))
    if not cases:raise ValueError('Benchmark has no cases')
    outcomes=[]
    for case in cases:
        expected=case.get('expected_document_ids')
        if case.get('human_reviewed') is not True or not case.get('reviewer') or not isinstance(expected,list) or not expected or not all(isinstance(i,str) and i for i in expected) or not case.get('question'):
            raise ValueError('Every benchmark case requires a reviewer, question and expected document IDs')
        found=search(case['question'],limit=limit)['evidence']
        ranked=[r['document_id'] for r in found];hits=[i+1 for i,key in enumerate(ranked) if key in expected]
        outcomes.append({'question':case['question'],'expected_document_ids':expected,'retrieved_document_ids':ranked,
                         'hit':bool(hits),'reciprocal_rank':1/min(hits) if hits else 0.0})
    return {'cases':len(outcomes),'hit_at_k':sum(r['hit'] for r in outcomes)/len(outcomes),
            'mrr_at_k':sum(r['reciprocal_rank'] for r in outcomes)/len(outcomes),'k':limit,'results':outcomes}
