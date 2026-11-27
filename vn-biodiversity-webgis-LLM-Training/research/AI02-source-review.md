# AI02 source review: v0.1.0

Reviewed 2026-11-13 by reading the existing JSONL and splitting implementation.
No model, training, database, test suite or dataset export was executed.

## Observed source groups

| Host | Documents | Decision |
| --- | ---: | --- |
| vncreatures.net (including www) | 19519 | Pending permission evidence; not automatically approved |
| dadangsinhhoc.mae.gov.vn | 1690 | Government domain is not itself a text reuse license |
| puhuong.nghean.gov.vn | 56 | Verify original authors/terms; no automatic approval |
| Missing host | 3187 | Recover provenance before approval |
| doi.org (Europe PMC/Crossref records) | 75 | Inspect article license and content type, not DOI host alone |

Some article metadata declares CC BY; some declares CC BY-NC-ND. These must not
be combined into a blanket Europe PMC permission. Existing records are primarily
publication metadata, not a retrieved full-text training corpus.

Crossref distinguishes reusable bibliographic metadata from copyrighted abstracts:
https://www.crossref.org/documentation/retrieve-metadata

The VNCreatures site could not be fetched by the research browser in this review.
No explicit permission was verified. This is UNKNOWN, not a finding that permission
is prohibited. A written permission or applicable published license can resolve it.
The owner's observation that the site has no copyright notice is not permission
to train on its descriptions. Copyright protection does not require a notice or
registration: https://www.wipo.int/en/web/copyright/protection . Keep all four
VNCreatures source groups unapproved until the rights holder's license or written
authorization is recorded. Species names and other facts can be used separately
from the site's narrative expression, subject to provenance and data quality review.

On 2026-11-13, a local smoke check confirmed that an unapproved VNCreatures group
produces no pretraining decisions. The focused pytest suite could not run because
the local `.venv` does not have pytest; no dependency was installed. This check
does not establish that the source is licensed or that the corpus is ready to train.

## Encoding damage

The 13 documents belong to five entities:

| Partition | Entity | Documents | Action |
| --- | --- | ---: | --- |
| train | animal_db_vn:ANIMAL-VN-00858, Macropodus spechti | 3 | Quarantine; recover original source |
| train | animal_db_vn:ANIMAL-VN-00859, Macropodus erythropterus | 3 | Quarantine; recover original source |
| train | animal_db_vn:ANIMAL-VN-00861, Trichopsis vittata | 3 | Quarantine; recover original source |
| train | insect_db_vn:INSECT-VN-00474 | 2 | Quarantine; placeholder species description also present |
| test | plant_db_vn:PLANT-VN-00444, Pholidota guibertiae | 2 | Keep original test snapshot; exclude from pretraining export |

The replacement character U+FFFD indicates lost information. Do not globally replace
it with an accented letter. Several texts also contain footer/navigation fragments.
The revised exporter writes every affected row to encoding-quarantine.jsonl and
excludes it regardless of source approval. Original dataset remains unchanged.

## Why validation is larger

Observed counts: train 2215 entities / 10444 documents; validation 2405 / 12271;
test 371 / 1812. The splitter assigns 70/15/15 by connected GROUP count, not by
document or entity count. It merges entities sharing content_hash or normalized
questions, including multi-entity examples. Unequal groups can dominate a split.

Observed shared content_hash clusters in validation include groups of 425, 376,
220, 179 and 120 documents. Their displayed document contents may differ because
the builder prepends species names; source content hashes can therefore still join
many entities. This explains why a nominal ratio is not a document ratio. Exact
connected-component sizes including question edges have not been recomputed here.

Do not repartition the already evaluated v0.1.0 to make training larger. For future
snapshots, review boilerplate before grouping and balance connected groups by token
or document weight. Never break leakage-linked groups just to achieve a ratio.

## Supplementary corpus plan

Preferred candidates: Vietnamese Wikipedia narrative text, self-authored text with
recorded ownership, and article full text with explicit compatible reuse terms.
This is a source plan, NOT downloaded or approved training data.

Wikimedia text usually uses CC BY-SA 4.0, with attribution and other conditions;
retain page/revision URL, history attribution and license. Do not assume the same
permission applies to images or embedded third-party quotations.
https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use
https://attribution.wikimedia.org/attribution-signals/license.html

Import supplementary text using the existing documents.jsonl contract in separate
train/validation/test folders and pass --additional-dataset. Keep attribution and
license in metadata. Preserve existing held-out entities; synonyms and paraphrases
need review beyond exact hashes. The exporter rechecks cross-dataset entity/content
leakage. It does not automatically license, download or approve supplementary data.

## Group review and export

The exporter now generates source-review-template.jsonl grouped by source name,
canonical host and declared license. Review ONE decision per group, with reviewer,
rights_evidence and conditions. Set approved_for_pretraining only when supported.
members_sha256 binds the decision to this exact set of documents and contents;
stale or mismatched decisions fail. Per-document decisions override group decisions.

Run a new audit in corpus-audit-v2; do not overwrite v1. After source review, pass
--source-review to export to a new output directory. Export retains provenance,
license metadata and conditions and stays blocked when rights are unresolved or
cross-partition leakage exists. No production-ready corpus is claimed in this review.

## Candidates from the supplied enrichment list

`configs/scientific-sources.json` records four GBIF occurrence datasets with
dataset URLs, UUIDs, DOI and declared license verified on the publisher pages.
They are candidates for occurrence, distribution and GeoAI enrichment, not a
narrative pretraining corpus. Individual media and third-party texts need
separate review. The CC BY-NC dataset also needs a noncommercial scope decision.

The supplied journal list is for discovery, not a blanket full-text license.
Government portals, SVW and PanNature also remain candidates pending explicit
reuse evidence. None of these sources were downloaded or approved in this step.

`biodiversity_ai.llm.stac_transformer` now defines a random-weight architecture.
`biodiversity_ai.llm.tokenizer_training` can train a new tokenizer after approved
text is exported. Neither pretraining nor fine-tuning has been executed.

## Owner-attested VNCreatures export (2026-11-13)

The dataset owner subsequently attested that they have lawful rights to use the
VNCreatures-derived descriptions in this project for model training. This is an
owner attestation, not an independently verified public license or permission to
redistribute the source text. Four snapshot-bound VNCreatures groups are recorded
in `artifacts/pretraining/corpus-audit-v2/vncreatures-owner-review.jsonl`; all
other source groups remain unapproved.

The local corpus CLI exported `artifacts/pretraining/corpus-v2` with 7,506 train,
7,418 validation and 1,344 test documents. The audit reports zero exact
cross-partition entity/content leaks and status `exported_pending_manual_quality_review`.
It excludes 13 encoding-damaged documents. This is an export, not a completed
quality review or a trained tokenizer/model. The generated
`training-approval-template.json` remains unapproved.

At the time of the `corpus-v2` export, GBIF entries in
`configs/scientific-sources.json` were candidate sources (`ingested: false`).
GBIF records are not part of that narrative corpus; their later structured
import is recorded separately below. No GBIF narrative pretraining material
was implicitly included by the corpus export.

## Structured GBIF import and tokenizer (2026-11-13)

The GBIF occurrence importer fetched all records returned by its search API for
three compatible datasets and saved them to `datasets/gbif-occurrences-v1`:
200 CC BY plant records, 497 CC0 Phong Nha - Ke Bang biodiversity records, and
386 CC0 butterfly records. The manifest records dataset keys, source API,
retrieval time, license, completeness and output hash. All 1,083 records have
GBIF occurrence URLs; 1,081 have coordinates. The CC BY-NC insect dataset was
not imported. These are structured evidence for RAG/GeoAI, not narrative
pretraining text, and they have not been written to PostgreSQL.

An automated audit flagged 493 VNCreatures-derived documents containing page
boilerplate. `artifacts/pretraining/corpus-v3` excludes those whole documents
without changing `corpus-v2`. A second audit at
`artifacts/pretraining/corpus-v3-quality-final/quality-report.json` reports
zero flagged documents and zero exact entity leaks, leaving 7,206 train,
7,283 validation and 1,286 test documents.

The tokenizer at `artifacts/pretraining/tokenizer-v1` was trained from the
`corpus-v3` train partition only. Its vocabulary has 16,000 tokens; train has
783,398 tokens and validation 1,115,706 tokens under this tokenizer. This is
tokenizer training, not Transformer pretraining or instruction fine-tuning.
The `corpus-v3/training-approval-template.json` stays false, so the model
training gate remains closed until the owner reviews quality and explicitly
approves the corpus. Automated QA cannot certify the scientific claims.
