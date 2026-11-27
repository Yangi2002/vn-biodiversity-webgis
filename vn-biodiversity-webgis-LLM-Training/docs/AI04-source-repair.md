# AI04 — quy trình v3: diagnostic trước, training sau

> **Bản sửa hiện tại, 27/11/2026:** xem [value learning v4](AI04-value-learning-v4.md).
> V4 thêm curriculum TRAIN, chống lặp từ giai đoạn nhỏ và đối chiếu cả chuẩn lẫn
> candidate v3.1; chưa có kết quả model mới. Hướng dẫn v2/v3 bên dưới là lịch sử.

> **Cập nhật 26/11/2026:** lượt value-standard hiện tại là
> [value-standard-tune-v3](AI04-value-learning-v3.md), dùng prompt cũ và input
> đóng băng. Hướng dẫn value-standard v2 và các lệnh `-ResearchArchive/-DataBundle`
> bên dưới là lịch sử, không dùng để chuẩn bị lượt mới. CLI hiện tại nhận
> `-FrozenBundle`. Chưa có kết quả model mới được xác nhận.

## Lượt sửa từ chuẩn evidence-value-SFT (yêu cầu mới)

Lượt được yêu cầu sau diagnostic ngày 26/11 dùng `prepare-value-standard.ps1`,
không dùng lệnh source-repair bên dưới. Nó khóa đúng `latest.pt` của
`STAC_BOT-evidence-value-sft-20261125T074938224172Z.zip`, SHA256
`22439c43c6b7ce5898ad988272ded9ca557304334fb345b31bce0478167303f7`.
ZIP diagnostic v3 chỉ cung cấp snapshot dữ liệu đã rà; checkpoint repair trong đó
không được dùng. Baseline được giữ nguyên byte trong `standard.pt` và `best.pt`
chỉ thay khi candidate đạt điều kiện so sánh.

Thay đổi nằm ở mục tiêu tối ưu của Transformer, không đổi số layer/chiều embedding
hoặc khởi tạo lại trọng số: CE trọng số số liệu/citation, margin so nguồn đúng với
nguồn sai cùng mục khác loài, unlikelihood cho n-gram lặp (không phạt gold đúng),
25% microbatch replay đúng tập train value-SFT và KL với baseline đóng băng.
Nguồn sai chỉ là đối chứng ranking, không phải đáp án đúng để SFT.

Bản đóng gói hiện tại là `value-standard-tune-v2`. Ngoài gold-history UL, cứ
8 bước model tự sinh raw tối đa 96 token trên một mẫu TRAIN dương. N-gram 4 token
lặp từ lần thứ ba (vượt số lần có trong gold) tạo tối đa 8 token negative. Code
forward lại đúng prefix tự sinh để tính unlikelihood hệ số 0,05, dùng chung lần
optimizer update hiện tại; không tăng số optimizer steps. Không đưa output sinh
vào positive target, không dùng development/confirmation để tạo negative. Log
`train-repeat-negatives.jsonl` ghi số candidate, vị trí và loss; log microbatch
tách `gold_repeat_candidates` khỏi negative tự sinh. Không có negative thì ghi 0.

Điểm `presented_supported_answers` chỉ tính raw answer không từ chối, được guard
theo question/history chấp nhận và trả sources. `presented_answerable_passed`
và `presented_conversation_passed` còn yêu cầu raw task pass; guard biến đáp án sai
thành refusal không tạo thành tích. Điều kiện chọn checkpoint yêu cầu các điểm
này không giảm, câu đúng được trình bày phải tăng và có hội thoại được trình bày
đúng, bên cạnh các kiểm tra raw trước đây. Synthetic không được coi là nguồn web
thật. Baseline và candidate đều chấm bằng cùng một phiên bản v2.

Prompt `value-source-v1` chỉ áp dụng cho lượt này; prompt v1 cũ vẫn là mặc định
cho các runner cũ. Các nhánh raw/controlled được đo riêng. Có baseline dùng prompt
cũ và baseline dùng prompt mới trên cùng đoạn nguồn, để không nhầm đổi prompt
với tăng chất lượng trọng số. URL/DOI lấy từ registry, không lấy từ text model sinh.

Một lần chạy tối đa 300 bước. 64 bước đầu tập trung mẫu TRAIN nhỏ đã đóng băng,
kèm replay. Nếu raw reading không tăng và đạt 50%, hoặc refusal dưới 75%, dừng
không tiếp tục toàn bộ train. Nếu baseline đã đạt các mức này thì chỉ yêu cầu giữ
được chúng. Đây là gate học được tác vụ, không phải mức chất lượng triển khai.
Sau warmup, không có development gain đủ điều kiện thì dừng; không tự retry.
Checkpoint mới phải tăng trả lời có ít nhất một ca hội thoại đúng, đồng thời
không giảm answerable/conversation/refusal, citation và support, không tăng lặp,
trên real và synthetic replay, ở cả raw và controlled, cả từng kind/facet và cặp
đổi dữ kiện. Confirmation chỉ duyệt hoặc bác thay thế cuối, không tìm epoch khác.
Nếu bác, candidate được giữ ở `development-best.pt`, `best.pt` khôi phục đúng byte
của standard. Bản chuẩn luôn ở `standard.pt` và ZIP gốc không bị ghi đè.

Builder giữ quarantine Re bạc và mọi mẫu context không phù hợp trong artifact;
không tự sửa hoặc duyệt reference để hợp thức hóa điểm. Kết quả tương đối tốt hơn
không tự đồng nghĩa AI04 hoàn tất, đạt 80% factual accuracy hay sẵn sàng phục vụ.

Các lệnh do anh chạy:

~~~powershell
Set-Location 'D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training'
.\.venv\Scripts\python.exe -m pytest tests/test_value_standard.py tests/test_evidence_value_focus.py tests/test_source_repair.py tests/test_source_protocol.py -q -p no:cacheprovider
~~~

~~~powershell
.\scripts\prepare-value-standard.ps1 -ResearchArchive 'C:\Users\Duong\Downloads\STAC_BOT-evidence-value-sft-20261125T074938224172Z.zip' -DataBundle 'D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training\artifacts\kaggle\stac-bot-source-diagnostic-20261126T064953347789Z.zip' -MaxSteps 300
~~~

Upload **một ZIP mới** được in ở `ONE INPUT ZIP`. Trong notebook Kaggle hiện tại,
thay một cell bằng nội dung file `KAGGLE CELL` được in ra, bật GPU và chạy riêng
cell đó. Không cần import notebook mới hay gắn thêm ZIP checkpoint. Script chuẩn
bị không load model hoặc train trên máy. Không dùng lại cell diagnostic cũ.

Kết quả lưu `standard.pt`, `latest.pt`, `best.pt`, raw/controlled predictions,
training metrics, `comparison-freeze.json` trong input bundle và
`value-standard-summary.json`. Đọc `selected_step`, `baseline_preserved`,
`relative_gain_on_both_frozen_probes` để phân biệt thực sự cải thiện với giữ
baseline. Các probe là tập con validation đã exposed, không phải final test.

AI04 vẫn chưa hoàn thành chất lượng. V3 triển khai chín hạng mục sửa pipeline; chưa có kết quả chạy chứng minh model đạt 80%. Không chạy lại pretraining hoặc tự thay model phục vụ.

Mặc định chuẩn bị/chạy **diagnostic**, chỉ inference trên checkpoint latest.pt thật, **0 optimizer steps**. Full training bị chặn nếu diagnostic không đạt, reference chưa được xử lý, donor thiếu đa dạng, hoặc bộ đánh giá/giới hạn context không cho phép đạt ngưỡng.

## Chín hạng mục

| Mục | Thực hiện trong code |
| --- | --- |
| 1. Đúng latest.pt | Diagnostic đọc latest.pt và data/train.jsonl từ cùng ZIP kết quả, kiểm tra checksum và hash training-pool gốc. Chọn tối đa 24 positive + 8 negative ngắn, chia facet/kind và không trùng parent. Giữ nguyên prompt/target đã thuộc training pool, không dùng gold để cắt source của probe. Các trường hợp bị loại do độ dài/chất lượng được đếm. |
| 2. Donor | Chọn nguồn khác entity, ưu tiên cùng facet, luân phiên theo số lần dùng và hash ID; thứ tự đầu vào không quyết định donor cố định. Chỉ dùng document thuộc entity của cùng partition. Có audit số document duy nhất, tỷ trọng nguồn lớn nhất và số case cùng facet. Audit không đạt thì không cho full training. |
| 3. Reference | Phát hiện footer/Web Admin/tin liên quan trong target; reference chưa xác minh literal support đi vào queue, không tự coi là sai khoa học. Source chunks bỏ các dòng boilerplate nhưng giữ tọa độ snapshot gốc. Mọi quarantine được phản ánh trong coverage; reference cần sửa phải có người review, hash record gốc và trích đoạn được nguồn hỗ trợ. |
| 4. Context | Model nhận model_input riêng gồm question/history/evidence đã đóng gói; bản gốc vẫn giữ trong record. Chọn chunk theo câu hỏi/history, không theo approved_answer/expected_answer/entity_ids gold. Giữ current question và entity anchor gần nhất, rút gọn câu assistant cũ dài; không bịa lịch sử sinh học. Mỗi chunk có source_char_span và source_content_sha256. Giữ số citation và thứ tự nguồn gốc. |
| 5. SFT đọc nguồn | Target QA đầy đủ không bị rút ngắn để nâng điểm. Thêm copy_sentence chỉ ở train: câu hoàn chỉnh được nguồn hỗ trợ, câu hỏi ghi rõ nhiệm vụ trích một câu. Auxiliary này bị loại khỏi điểm QA/diagnostic gate. Train chỉ giữ target còn được context đã chọn hỗ trợ và đủ budget sinh. |
| 6. Điểm thành phần | Có citation number validity/match, citation entity-reference proxy, intent-reference proxy, số liệu/đơn vị, phủ định, literal claim coverage, nguồn trích, repetition, finish reason và reference visibility. Whole-reference proxy vẫn tách riêng. Factual accuracy và completeness ngữ nghĩa chưa review vẫn null; không giả làm kết quả chuyên gia. |
| 7. Hội thoại | followup, explicit_switch, history_switch, intent_switch, multi_turn, updated_evidence. Ca updated dùng tình huống trước thiếu nguồn, nay có nguồn thật; không tạo số liệu sinh học giả cho loài thật. Có bài contract API opt-in riêng; không nhận kết quả model serving cũ làm bằng chứng native model. |
| 8. Sinh lặp/dừng | Diagnostic chạy raw greedy và controlled (no-repeat 4-gram, penalty 1.1) trên cùng case/checkpoint. Lưu riêng answer/score/presentation; raw score không bị thay bằng controlled hoặc guard. Có eos, token_limit, context_limit, no_valid_token, repetition_stopped. |
| 9. Freeze/điểm dừng | evaluation-freeze.json khóa records, correction log, donor audit, code chấm/context/generation và ngưỡng. Tính cả giới hạn điểm tối đa khi context mất nguồn hoặc reference vượt budget. Full train cần diagnostic bound đúng checkpoint/probe/data/code/freeze và dữ liệu đạt. Nếu một epoch không có raw reading gain đủ điều kiện thì dừng, không tự cộng epoch. |

## Diễn giải diagnostic

- probe-raw-predictions.jsonl chứa raw answer, score, checkpoint hash và controlled_generation riêng.
- probe-inputs.jsonl giữ đúng các input/reference của probe, được bind vào gate bằng hash.
- diagnostic-summary.json tách raw, controlled và một probe development đã exposed.
- diagnostic-gate.json ghi reading_viability_passed, evaluation_ready, training_data_ready và large_training_permitted.
- evaluation-freeze.json và reference-review-template.jsonl đi kèm output.

Reading viability yêu cầu ít nhất 16 positive, 4 negative; raw positive/refusal đạt ít nhất 95%. Đây là kiểm tra đã học được tác vụ trên training pool, **không phải** độ đúng held-out hoặc chứng chỉ phục vụ. Controlled/guard không thể cứu một raw diagnostic thất bại.

Nếu checkpoint không có đủ mẫu ngắn hợp lệ, gate không đạt do thiếu bằng chứng. Nếu đọc train không đạt, không chạy full train tiếp. Cần xem encoding/mục tiêu/năng lực đọc nguồn. Nếu đọc train đạt mà development thấp, điều tra tổng quát hóa/dữ liệu. Không tự hứa số epoch đạt 80%.

Đối với full training, mục tiêu đánh giá vẫn là 80% answerable và conversation, 95% refusal, thêm kiểm tra từng kind/facet. Những mức này vẫn chỉ là proxy trích nguồn cho đến khi có review nội dung. Không tự đóng AI04/release.

## Lệnh để anh chạy

Các lệnh này do anh chạy; em không chạy test, đóng gói, inference hoặc training thay anh.

1. Kiểm tra code:

~~~powershell
Set-Location 'D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training'
.\.venv\Scripts\python.exe -m pytest tests/test_source_repair.py tests/test_source_protocol.py tests/test_source_repair_kaggle_selection.py tests/integration/test_native_history_contract.py -q -p no:cacheprovider
~~~

Bài integration được skip mặc định; test thường không gửi request mạng. Nếu thiếu pytest, cài riêng vào đúng venv rồi chạy lại. Không coi skipped là đã kiểm tra bộ nhớ ứng dụng.

2. Chuẩn bị một bundle diagnostic từ model mới nhất:

~~~powershell
.\scripts\prepare-source-repair.ps1 -Mode Diagnostic -ResearchArchive 'C:\Users\Duong\Downloads\STAC_BOT-source-repair-20261126T040506027093Z.zip'
~~~

Script chỉ đọc archive/review dữ liệu/tokenize/đóng gói; không chạy model tại máy. Nó in ONE INPUT ZIP, KAGGLE CELL và REFERENCE REVIEW. -Epochs không khiến diagnostic train.

3. Upload ZIP mới thành dataset Kaggle, Add Input, bật GPU. Dán **RUN_KAGGLE_CELL.py được in ra ở bước 2** thay một cell cũ rồi chạy riêng cell đó.

Cell được đóng gói có BUNDLE_ID của chính lượt này, tránh nhầm nhiều input. Không dùng lại cell v2 có SHA cố định. Màn hình phải ghi Mode: diagnostic và DIAGNOSTIC ONLY — 0 training steps. Kết quả là ZIP STAC_BOT-source-diagnostic-..., không phải checkpoint mới.

## Làm sạch reference có review

Reference nghi footer như Re bạc sẽ được đưa vào data/reference-review-template.jsonl. Diagnostic vẫn đo được model khi reference chưa xử lý, nhưng full training bị chặn.

Giữ lại những dòng anh đã kiểm tra nguồn; điền approved_answer là trích đoạn đúng và đủ cho câu hỏi, approved_for_evaluation=true, reviewer có tên. Không thay source/query để làm khớp đáp án model. original_record_sha256 khóa bản trước sửa. Không sửa 20 original refusal.

~~~powershell
.\scripts\prepare-source-repair.ps1 -Mode Diagnostic -ResearchArchive 'C:\Users\Duong\Downloads\STAC_BOT-source-repair-20261126T040506027093Z.zip' -ReferenceReview '<file-reference-da-review.jsonl>'
~~~

Code giữ cả original-validation.jsonl (138 dòng gốc), adjudicated-validation.jsonl và reference-changes.jsonl. Quarantine không biến mất khỏi coverage. Không xóa ca khó để nâng điểm.

Nếu upper bound của một nhóm dưới ngưỡng vì context/reference quá dài, freeze không ready: cần xử lý cách cung cấp context hoặc thiết kế bài hỏi trước khi chi thêm GPU. Không tự cắt reference, đổi nhãn thành từ chối hoặc tăng epoch để che giới hạn này.

## Full train chỉ sau diagnostic hợp lệ

Chỉ dùng khi gate đã cho phép và các hash còn khớp:

~~~powershell
.\scripts\prepare-source-repair.ps1 -Mode Train -ResearchArchive '<ZIP-ket-qua-co-latest.pt>' -DiagnosticArchive '<ZIP-diagnostic-da-dat>' -ReferenceReview '<reference-review-cung-ban-da-diagnostic>' -EvaluationLock '<evaluation-freeze.json-cung-ban>' -Epochs 2
~~~

ReferenceReview có thể bỏ nếu không có correction. EvaluationLock là khóa được duy trì giữa các lần chuẩn bị; nếu data/reference/donor/scoring đổi thì dừng thay vì âm thầm dùng bộ khác. Gate vẫn bind freeze kể cả không truyền tùy chọn lock.

Builder kiểm tra checksum diagnostic, input snapshot, prompt/reference trong predictions, đúng checkpoint và tính lại reading counts từ raw answers. Runtime kiểm tra lại gate trước khi load model/optimizer cho training. Không có tùy chọn bỏ qua gate.

Full trainer lưu latest-train-probe-predictions.jsonl và feedback từ **latest sau cập nhật, trước khi load best**, sửa lỗi diagnostic dựa trên selected baseline của các lượt trước. Feedback không tự được duyệt hoặc nạp lại; -Feedback vẫn cần review/source hash và chỉ cho entity train.

Nếu sửa reference/data/code sau diagnostic, hash đổi: phải diagnostic lại trên bundle đúng phiên bản. Việc đó chỉ inference, không tự train thêm. Giữ input và output ZIP để bảo toàn checkpoint cha và snapshots.

## App/history contract và phạm vi

API hiện tại nhận question và history: string[] do client cung cấp, tối đa 6 câu. Không có session_id trong contract này, nên không được nói đã có lưu trí nhớ phiên bền vững.

Bài tests/integration/test_native_history_contract.py kiểm tra hỏi tiếp, đổi loài và request độc lập không thừa kế history. Nó chỉ chạy khi đồng thời có STAC_RUN_NATIVE_INTEGRATION=1, STAC_TEST_ANSWER_URL (URL đầy đủ của endpoint), STAC_TEST_CHECKPOINT_SHA256; bearer token nếu cần nằm ở STAC_TEST_BEARER_TOKEN. Nó yêu cầu response trả native_checkpoint_sha256 khớp model đang kiểm tra. API serving hiện tại chưa trả field này, nên chưa thể xác nhận native integration; không sửa hoặc đưa model chưa đạt vào phục vụ trong lượt này.

Model history fixtures không thay thế kiểm thử bộ nhớ/nguồn/ảnh thật trong ứng dụng. Không crawl thêm bài báo, không dùng external pretrained model để thay thành tích native model. Metadata DOI/tác giả/năm/URL chỉ đến từ snapshot có sẵn.

Validation đã exposed nhiều lần. V3 không mở hoặc đóng gói final test; vẫn cần final evaluation độc lập sau khi chốt thiết kế. AI04 tiếp tục ở trạng thái đang thực hiện.
