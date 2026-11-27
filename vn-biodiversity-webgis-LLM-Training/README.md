# VN Biodiversity WebGIS AI

Python workspace for machine learning, NLP, computer vision, generative AI,
and language-model research used by VN Biodiversity WebGIS.

## Package areas

- `vision`: species identification and image/video analysis.
- `ml`: classical machine learning and GeoAI workflows.
- `nlp`: scientific text processing and information extraction.
- `genai`: generated descriptions and multimodal enrichment.
- `llm`: language-model training, evaluation, and RAG experiments.

Datasets and generated artifacts are intentionally excluded from Git. Keep
reproducible preparation and training code in `training` and experiment work in
`notebooks`.

## Fresh STAC_BOT training bundle (PowerShell)

Run from this project directory:

```powershell
.\scripts\prepare-fresh-training-bundle.ps1 -ReviewOnly
.\scripts\prepare-fresh-training-bundle.ps1 -ApproveCorpus -PretrainSteps 4000 -Epochs 3
```

The first command reviews existing data without training or creating a bundle.
The second records the owner's explicit acceptance of the current corpus for a
research run and writes a new ZIP plus `STAC_BOT-fresh-training.ipynb` under
`artifacts/kaggle/stac-bot-fresh-*`. It never runs training locally and never
packages old model checkpoints. It does not fetch or manufacture a larger corpus.

Upload the ZIP as a new Kaggle dataset, import the generated notebook, attach that
new dataset, enable GPU, and Run All. The notebook finds the bundle without a
hardcoded account/dataset slug. Torch must be available; if tokenizers is missing,
the notebook installs it (Kaggle internet must then be enabled).

The pipeline screens/tokenizes SFT before pretraining, initializes a Transformer
from random weights (no resume), fine-tunes its new pretraining checkpoint, and
evaluates its new SFT candidate on validation with provided and BM25 evidence.
The comparison baseline is the pretraining checkpoint from this SAME run, not a
historical model. Input hashes and checkpoint lineage are checked. No final-test
evaluation is run. Download `/kaggle/working/STAC_BOT-fresh-v1.zip` afterwards.

Review findings: the existing corpus has 783,398 train tokens under tokenizer-v1;
this is a small domain research corpus, not sufficient evidence of a capable
general-language LLM. The default 4,000-step budget is not a convergence claim.
If local tokenizers is unavailable, context-length filtering is explicitly
deferred to the notebook and must pass before GPU pretraining starts. SFT best
selection includes the parent baseline; `selected_sft_step: 0` means fine-tuning
did not improve validation loss. Factual accuracy, grounding and hallucination
still require review of the generated predictions; loss and valid citation
numbers alone do not establish correctness.

## Repair a preserved research run

For the reviewed fresh-v4 run, keep its output ZIP unchanged and prepare a repair
bundle from PowerShell (the command does not train locally):

```powershell
.\scripts\prepare-fresh-training-bundle.ps1 -ApproveCorpus -Epochs 2 -ResearchArchive "C:\Users\Duong\Downloads\STAC_BOT-fresh-v4-20261123T081226781301Z.zip"
```

Upload the NEW repair ZIP as a dataset, import its generated
`STAC_BOT-repair-training.ipynb`, and also attach the ORIGINAL research output ZIP
as a separate dataset. Enable GPU and Run All. The notebook binds both original
checkpoint hashes. It retunes from the preserved pretraining checkpoint with a
new optimizer and lower learning rate, without rerunning pretraining or
overwriting the original SFT. It compares the repaired candidate with that
original SFT using identical inputs and decoding controls.

Changes in this experiment:

- Query/history-only entity and question-section resolution restrict BM25.
  Ambiguous names produce no evidence. Long documents use exact source prefixes
  with recorded spans and hashes instead of being discarded completely.
- Retrieved inputs preserve original references as diagnostic metadata and clear
  answer/refusal gold labels until reviewed against the changed evidence.
- Training quarantines answers without conservative lexical source support and
  removes duplicate extractive augmentation. Validation record content remains
  unchanged, including IDs, labels and tokens (line endings may differ locally).
- Both original and repaired SFT are evaluated with raw decoding and with
  repetition controls, so training and decoding effects can be inspected apart.
  `answer` always preserves the model output. `guarded_answer` can be a
  deterministic refusal and must not be counted as improved model accuracy.

CPU regression, without training or touching original weights:

```powershell
.\.venv\Scripts\python.exe scripts/review_repair_pipeline.py --research-archive "C:\Users\Duong\Downloads\STAC_BOT-fresh-v4-20261123T081226781301Z.zip" --output artifacts/evaluation/my-new-repair-review
```

These are development-set diagnostics, not final-test accuracy or evidence that
the model has learned grounding. Model quality must be checked after the repair
run. Lexical screening can reject valid paraphrases; rejected cases remain in
the review queue. No new corpus is fabricated by this workflow.

## Guard v3 and evidence-reading diagnostics (no training)

Guard v3 rejects empty/pronominal answers such as `Loài này. [1]` and answers
that merely repeat a source title. Useful short facts such as `VU`, `Có độc`,
`70 mm` and `Việt Nam` remain eligible. Lexical matching checks token boundaries
and prevents dropping a nearby source negation. These conservative checks are
not a scientific truth oracle or a completeness score.

The synthetic reading suite contains 17 development cases: paired changes of
size, location, activity, conservation status, use and negation, plus empty or
wrong evidence, citation numbering and follow-up history. It is never used for
SFT. Refusing every question cannot pass it. Task scores use the raw model
answer, never the guard's deterministic replacement.

To recheck frozen predictions and run inference on the existing repair
checkpoint using CPU (requires the existing `transformer` dependencies):

```powershell
.\.venv\Scripts\python.exe scripts/review_guard_reading.py --research-archive "C:\Users\Duong\Downloads\STAC_BOT-repair-v2-20261125T023719858892Z.zip" --output artifacts/evaluation/my-new-guard-reading-review --run-reading --device cpu --threads 4
```

Use a new output path on every run. Omit `--run-reading` for guard-only rescoring
without loading model weights. The original archive, raw predictions and review
labels are preserved. Reports keep old decisions and new `posthoc_guard_v3`
decisions separately. The generated report ZIP excludes checkpoint weights.
Record the runtime in the report: CPU inference need not be bitwise-identical
to the original CUDA run. Development probe scores are not final-test accuracy.

## AI04 small-learning diagnostic before another full training round

This bounded experiment checks whether the native model can learn 16 short,
self-authored synthetic train cases. It preserves the 17 reading-v1 development
records using a fixed content hash. Train names, prompts and answerable targets
are disjoint from development. The shared refusal template is intentionally
allowed. Synthetic facts are exercise content, not claims about real species.

Prepare one self-contained input ZIP in PowerShell:

```powershell
.\scripts\prepare-small-learning-bundle.ps1 -ResearchArchive "C:\Users\Duong\Downloads\STAC_BOT-repair-v2-20261125T023719858892Z.zip"
```

The ZIP includes the original repair checkpoint, matching config/tokenizer,
source, the two probe partitions, a hash manifest, and `RUN_KAGGLE_CELL.py`.
The original archive is read-only. Packaging does not train a model. Add
`-ReviewOnly` to check the inputs without writing a ZIP. The default maximum is
400 optimizer updates, evaluated every 50 updates; these are diagnostic budgets,
not a recommended full-training schedule.

Upload that ZIP as ONE Kaggle dataset. In the existing notebook replace the old
training cell with the contents of `RUN_KAGGLE_CELL.py`, enable GPU, and run only
that cell. No second dataset or historical notebook state is required.

The diagnostic starts from the preserved repair checkpoint with a new optimizer,
zero weight decay and dropout disabled, intentionally making memorization easier.
It uses the native label-shifting, batching and causal Transformer code. Raw
greedy generation determines whether all 16 training targets were learned;
guard refusals do not count. A checkpoint is saved based on TRAIN ONLY, then the
17 development cases are evaluated exactly once. Development is not used to
adjust steps or select a checkpoint, and it is not an independent final test.

Results distinguish failure to establish memorization within this budget from
memorization with limited transfer and passing these development probes. None
of those outcomes certifies scientific correctness or completes model release.
The resulting `diagnostic.pt` is explicitly marked diagnostic-only and never
overwrites the original model.

## Diverse evidence-reading SFT curriculum

This stage addresses the diagnostic finding that the model memorized 16 train
answers but did not read new values from evidence. It creates owned SYNTHETIC
exercises under explicitly fictitious species names; it does not fabricate a
real biodiversity corpus, real source URLs, image provenance or scientific facts.

The default generator writes 3,072 train, 576 development and 576 assessment
records. Partitions use separate species names and fact pools. Each includes
counterfactual pairs (same question, changed fact), direct copying, shuffled
distractor sources and citation numbers, follow-ups, explicit and historical
entity switches, updated evidence overriding an earlier answer, and refusal
cases. Original reading-v1's 17 cases remain unchanged and excluded from train.

First run the new tests yourself:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_evidence_curriculum.py -q -p no:cacheprovider
```

Then prepare one self-contained dataset, using the preserved REPAIR result ZIP
as the source (not the overfit small-learning diagnostic checkpoint):

```powershell
.\scripts\prepare-evidence-curriculum.ps1 -ResearchArchive "C:\Users\Duong\Downloads\STAC_BOT-repair-v2-20261125T023719858892Z.zip"
```

Add `-ReviewOnly` for dataset/hash/context checks without writing a bundle. The
command audits all targets and split boundaries, refuses over-context examples,
and packages source, checkpoint, config/tokenizer, partitions and
`RUN_KAGGLE_CELL.py`. The original archive is read-only. No training occurs locally.

Upload the generated ZIP as ONE Kaggle dataset. Replace only the existing
training cell with the following; enable GPU and run just that cell:

```python
from pathlib import Path
import runpy
scripts = [p.parent / "RUN_KAGGLE_CELL.py"
           for p in Path("/kaggle/input").rglob("evidence-curriculum-manifest.json")
           if (p.parent / "RUN_KAGGLE_CELL.py").is_file()]
assert len(scripts) == 1, f"Expected one curriculum dataset: {scripts}"
_ = runpy.run_path(str(scripts[0]), run_name="__main__")
```

The new cell keeps environment variables inside a function and does not print
them. Assigning runpy's return value also prevents the notebook from dumping its
namespace. Do not print the environment or the runpy result.

The initial budget is 1,200 batch updates (8 examples/update), LR 1e-4 with warmup
and cosine decay, with normal training dropout and weight decay 0.01. Sampling
progresses from direct facts to distractors/citations and full conversation
examples. This is a starting experiment budget, not a convergence guarantee.
Every 200 steps, a fixed 48-case development probe ranks checkpoints by task
passes, then successful counterfactual pairs, then loss. The untouched parent
baseline is included; `baseline_selected: true` means tuning did not beat it.

Only after selecting the checkpoint does the model run on full development,
assessment and the old 17 regression cases. Output retains raw model answers;
deterministic guard replacements are not model successes. The report separates
task families and explicitly leaves real-source, image and backend chat-memory
integration untested. Supplied history tests context use, not session storage.
Nothing automatically publishes the model or marks AI04 quality as achieved.

Implementation files and tests are supplied for review; run the commands above
to validate and package them. Do not treat unexecuted tests as having passed.

## One bounded revision of the standard curriculum result

Keep `STAC_BOT-evidence-curriculum-20261125T041502717976Z.zip` as the standard
baseline. The revision uses its selected `best.pt`, config and tokenizer, and
reconstructs the EXACT same curriculum partitions, checking every record hash
against the original input manifest. The previous repair ZIP is no longer an
input requirement for this revision. The standard archive is never overwritten.

Only the training/selection recipe changes:

- Same-question/different-fact training pairs appear together in a batch.
  A small margin loss favors the correct target over the other pair's wrong
  target, using TRAIN examples only. Its weight is 0.2 and NLL margin is 0.3.
- Conversation, entity switches and updates appear from the first steps.
  Default batch: paired positives, two conversation examples, one refusal and
  another positive; it is not a refusal-only curriculum.
- No new checkpoint can replace the baseline before step 200, before all four
  conversation families have appeared, or without at least one more answerable
  development-probe case passing. Refusal and conversation passes must not fall
  below baseline. Candidate ordering prioritizes answerable/conversation success,
  then complete fact-change pairs, refusal, and loss. If no candidate qualifies,
  `baseline_selected: true` preserves the standard model as the selected result.

The default is ONE 600-update continuation at LR 5e-5 with a new optimizer.
There are no automatic retries, dataset expansion or additional training rounds.
This is an experimental refinement, not a guarantee that the model will improve.

Run the new tests yourself, from this project directory:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_evidence_curriculum_revision.py -q -p no:cacheprovider
```

After tests pass, prepare ONE self-contained dataset:

```powershell
.\scripts\prepare-evidence-curriculum-revision.ps1 -ResearchArchive "C:\Users\Duong\Downloads\STAC_BOT-evidence-curriculum-20261125T041502717976Z.zip"
```

Add `-ReviewOnly` for read-only source/data/context checks without creating a ZIP.
Upload the generated ZIP as one Kaggle dataset and replace only the current
training cell with:

```python
from pathlib import Path
import runpy
scripts = [p.parent / "RUN_KAGGLE_CELL.py"
           for p in Path("/kaggle/input").rglob("evidence-curriculum-revision-manifest.json")
           if (p.parent / "RUN_KAGGLE_CELL.py").is_file()]
assert len(scripts) == 1, f"Expected one curriculum revision dataset: {scripts}"
_ = runpy.run_path(str(scripts[0]), run_name="__main__")
```

Run that cell with GPU enabled. The result ZIP contains new candidate checkpoints,
raw predictions, the standard model's report and per-family comparisons.
The assessment partition has already been evaluated in the standard run; it is a
frozen comparison set, not a new independent final test. It remains excluded from
the optimizer and checkpoint selection. Real-source, image and backend memory
integration are still untested. No model is published automatically.

The revision implementation and tests are supplied without running tests,
packaging or training on the user's behalf; execute the commands above to check
and run the revision.

## Value-focused SFT: short extraction and important-token loss

This opt-in variant retains the standard curriculum result as the parent.
It keeps every original train record, all 576 development and 576 assessment
records, and the exposed 17 reading cases. Only TRAIN receives additional owned
synthetic exercises. No real occurrence statements, source websites or images
are manufactured.

The default adds 512 short exercises (64 groups x 8): changing measurements,
place names, shuffled citation/source positions, current evidence overriding a
previous answer, and missing-source refusal. Added entities and complete prompts
are disjoint from evaluation. Numeric and geographic WORD VALUES can overlap
across partitions intentionally; they are vocabulary to copy, not partition IDs.
The generator does not inspect or import evaluation records. Therefore the old
assessment remains an exposed frozen comparison set, not an unseen-value or
independent final-test claim.

The objective uses token offsets from the same answer encoding as the native SFT
encoder. Prompt/padding positions have weight zero, ordinary answer and EOS
positions weight one, required fact spans weight four, and citation spans weight
two. Both the SFT and contrastive terms use these weights. Logs retain the normal
unweighted SFT loss separately; weighted training loss should not be compared
directly to older unweighted loss numbers. Missing or unalignable fact spans
fail preflight instead of silently dropping supervision.

For the first 200 updates, paired slots emphasize the short exercises. Later,
each batch mixes a short pair with a standard pair; conversation and refusal
examples remain present from the beginning. Development eligibility also
requires an additional complete counterfactual pair to pass, so one guessed
fixed value is insufficient to replace the baseline. The existing refusal
non-regression check remains enabled. No assessment labels select a checkpoint.

Run the new tests yourself:

```powershell
Set-Location "D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training"
.\.venv\Scripts\python.exe -m pytest tests/test_evidence_value_focus.py tests/test_evidence_curriculum_revision.py -q -p no:cacheprovider
```

After those pass, prepare one input ZIP (checkpoint included):

```powershell
.\scripts\prepare-evidence-value-sft.ps1 -ResearchArchive "C:\Users\Duong\Downloads\STAC_BOT-evidence-curriculum-20261125T041502717976Z.zip"
```

`-ReviewOnly` audits data, original-record hashes, context and offset alignment
without packaging. The default remains 600 new updates at LR 5e-5. Input data
totals are 3,584 train, 576 development and 576 assessment. This is an experiment
budget, not a promise of improved answers.

Upload the new ZIP as ONE dataset and replace the current Kaggle training cell:

```python
from pathlib import Path
import runpy
scripts = [p.parent / "RUN_KAGGLE_CELL.py"
           for p in Path("/kaggle/input").rglob("evidence-value-sft-manifest.json")
           if (p.parent / "RUN_KAGGLE_CELL.py").is_file()]
assert len(scripts) == 1, f"Expected one value-focused dataset: {scripts}"
_ = runpy.run_path(str(scripts[0]), run_name="__main__")
```

The function-scoped cell does not print environment variables. Results use the
`STAC_BOT-evidence-value-sft-*` prefix and report `variant: value_focus_v1` inside
`curriculum-revision-summary.json`. Original archives remain untouched. Raw
answers determine task scores; guard replacements never count as model success.
Real-source/image/backend-memory integration is still outside this experiment.
Code and tests are provided without executing tests, packaging, or training on
the user's behalf.


