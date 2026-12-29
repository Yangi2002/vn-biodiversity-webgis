"""Evaluate raw grounded responses and paired changes independently of RAG rendering."""

from collections import Counter, defaultdict

TARGET = 0.80


def select_cases(records, limit):
    """Keep both versions together and give each evidence axis coverage."""
    from .train import select_validation

    pairs, singles = defaultdict(list), []
    for row in records:
        if row.get('pair_id'):
            pairs[row['pair_id']].append(row)
        else:
            singles.append(row)
    groups = [rows for rows in sorted(pairs.values(),key=lambda r:r[0]['pair_id']) if len(rows)==2]
    representatives = [{**group[0],'source_table':group[0]['quality_axis']} for group in groups]
    chosen,_ = select_validation(representatives,max(1,limit//4)) if representatives else ([],{})
    frozen = [item for _,row in chosen for item in pairs[row['pair_id']]]
    if len(frozen)<limit and singles:
        rest,_ = select_validation(({**r,'source_table':r['quality_axis']+':'+r.get('catalog_group','')}
                                     for r in singles),limit-len(frozen))
        frozen.extend(r for _,r in rest)
    return frozen


def grade(examples, report):
    predictions = report['predictions']
    if len(examples) != len(predictions) or not examples:
        raise ValueError('Expected an aligned nonempty evaluation')
    totals, passes = Counter(), Counter()
    pairs = defaultdict(list)
    refusals = [0, 0]
    for row, prediction in zip(examples, predictions, strict=True):
        if (row['entity_id'], row['question'], row['answer']) != (
                prediction['entity_id'], prediction['question'], prediction['reference']):
            raise ValueError('Predictions do not match the frozen evaluation rows')
        if row.get('should_abstain'):
            refusals[0] += prediction['score']['exact']
            refusals[1] += 1
            continue
        status = prediction.get('grounded')
        if not status:
            raise ValueError('Grounded claims must be scored using the raw model output')
        group = row['quality_axis']
        totals[group] += 1
        passes[group] += status['passed']
        if row.get('pair_id'):
            pairs[row['pair_id']].append((row['question'], row['answer'], prediction['answer'], status['passed']))
    for pair in pairs.values():
        if len(pair)!=2 or pair[0][0]!=pair[1][0] or pair[0][1]==pair[1][1]:
            raise ValueError('Counterfactual evaluation needs two distinct answers to the same question')
    per_axis = {axis:{'passed':passes[axis],'cases':total,'rate':passes[axis]/total}
                for axis,total in sorted(totals.items())}
    success = sum(all(case[3] for case in pair) and pair[0][2]!=pair[1][2] for pair in pairs.values())
    grounded = sum(passes.values())/sum(totals.values()) if totals else 0.0
    contrast = success/len(pairs) if pairs else 0.0
    refusal = refusals[0]/refusals[1] if refusals[1] else 0.0
    required = {'profile','environment','external'}
    return {'passed': (required <= per_axis.keys() and grounded>=TARGET and contrast>=TARGET
                       and refusal>=TARGET and all(per_axis[k]['rate']>=TARGET for k in required)),
            'target':TARGET,'raw_grounded_rate':grounded,'grounded_cases':sum(totals.values()),
            'grounded_passes':sum(passes.values()),'by_axis':per_axis,
            'contrast_pairs':len(pairs),'contrast_pairs_passed':success,'contrast_rate':contrast,
            'refusal_accuracy':refusal,'refusal_cases':refusals[1]}
