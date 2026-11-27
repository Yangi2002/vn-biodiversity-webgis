"""Snapshot-bound source-group review; permission is never inferred from a domain."""

import hashlib
import json
from collections import defaultdict
from urllib.parse import urlparse


def group_sources(documents):
    groups = defaultdict(list)
    for partition, row, text, text_hash in documents:
        metadata = row.get("metadata") or {}
        host = urlparse(row.get("source_url") or "").hostname or "missing"
        key = (row["source_name"], host.removeprefix("www."),
               str(metadata.get("license") or metadata.get("license_url") or "unknown"))
        groups[key].append((partition, row, text, text_hash))
    return groups


def source_templates(documents):
    result = []
    for key, members in sorted(group_sources(documents).items()):
        encoded = json.dumps(key, ensure_ascii=False)
        members_digest = hashlib.sha256(json.dumps(sorted(
            (p, r["document_id"], h) for p, r, _, h in members
        ), ensure_ascii=False).encode()).hexdigest()
        result.append({"group_id": hashlib.sha256(encoded.encode()).hexdigest()[:20],
                       "source_name": key[0], "host": key[1], "declared_license": key[2],
                       "documents": len(members), "members_sha256": members_digest,
                       "example_urls": list(dict.fromkeys(r.get("source_url") for _, r, _, _ in members))[:3],
                       "approved_for_pretraining": False, "reviewer": "", "rights_evidence": "",
                       "conditions": "", "note": "Approve only after checking the rights for this exact group."})
    return result


def expand_source_review(documents, reviews):
    current = {r["group_id"]: r for r in source_templates(documents)}
    reviewed = {}
    for row in reviews:
        key = row["group_id"]
        if key in reviewed:
            raise ValueError(f"Duplicate source group: {key}")
        if key not in current or row.get("members_sha256") != current[key]["members_sha256"]:
            raise ValueError(f"Source review does not match dataset snapshot: {key}")
        reviewed[key] = row
    decisions = {}
    for key, members in group_sources(documents).items():
        group_id = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:20]
        decision = reviewed.get(group_id, {})
        if decision.get("approved_for_pretraining") is not True:
            continue
        if not all(isinstance(decision.get(k), str) and decision[k].strip()
                   for k in ("reviewer", "rights_evidence")):
            raise ValueError(f"Approved source group needs reviewer and rights evidence: {group_id}")
        for _, row, _, text_hash in members:
            decisions[row["document_id"]] = {
                "approved_for_pretraining": True, "content_sha256": text_hash,
                "reviewer": decision["reviewer"], "rights_evidence": decision["rights_evidence"],
                "conditions": decision.get("conditions", ""), "group_id": group_id}
    return decisions
