# Value learning v4 — curriculum và đối chiếu hai checkpoint

Ngày 27/11/2026. Đây là bản sửa pipeline, chưa phải một model được chứng minh tốt hơn.
Không khởi tạo lại hoặc tăng số layer. Không nối tiếp candidate v3.1.

Bundle đã tạo: `artifacts/kaggle/stac-bot-value-learning-20261127T031114074251Z.zip`.
Cell: thư mục cùng tên, `RUN_KAGGLE_CELL.py`.
Static verify đã qua 108/108 hash, parse 91 file Python. Bảy partition gốc khớp
hash v3.1; ba stage đều đủ 32 mẫu, mỗi mẫu 16 lượt và tám rollout được lên lịch
trong 64 bước. Chưa chạy pytest, inference hoặc training trên model tại máy.

## Thay đổi có phạm vi rõ ràng

Checkpoint khởi đầu vẫn là evidence-value-SFT `latest.pt`, SHA256
`22439c43c6b7ce5898ad988272ded9ca557304334fb345b31bce0478167303f7`.
Prompt cũ và bảy tập dữ liệu của v3.1 giữ nguyên hash. Không đổi reference,
question, history, evidence, citation hoặc membership của development/confirmation.

Thêm hai tập con từ các record TRAIN đã có:

| Bước | Tập học | Thành phần |
| --- | --- | --- |
| 1–64 | reading_copy | 32 bài copy_sentence, một nguồn, không hội thoại |
| 65–128, nếu đạt stage trước | reading_direct | 24 câu trực tiếp + 8 mẫu từ chối train cũ |
| 129–192, nếu đạt stage trước | train_probe cũ | 24 câu cần trả lời + 8 câu từ chối, giữ nguyên |
| 193–300, nếu đạt các stage trước | train + replay_train | Train nguồn thật, replay và các mục tiêu giữ khả năng cũ |

Selection curriculum không đọc output model hoặc dữ liệu đánh giá. Chọn đều các
facet bằng thứ tự hash cố định, không trùng parent giữa positive copy và direct.
Chỉ lấy target sẵn có dài tối đa 64 token, đủ context và được nguồn hỗ trợ;
không viết lại hoặc cắt ngắn đáp án QA để tăng điểm. Mỗi stage 32 mẫu được duyệt
hết trước khi lặp, batch hiệu dụng 8, mỗi mẫu 16 lượt trong 64 bước.

Learning rate 5e-5 trong ba stage nhỏ, 1e-5 sau đó. CE giữ trọng số số liệu 3,
citation 2 và EOS 1. Gold-history UL giữ hệ số 0,05. Raw rollout chống lặp bắt
đầu ở bước 8, lặp lại mỗi 8 bước, tối đa 96 token; hệ số 0,05. Các mẫu rollout
đi qua lịch lấy mẫu không lặp trước khi duyệt hết. Chỉ output lặp trên TRAIN tạo
negative; output model không bao giờ trở thành nhãn đúng. Có log phase, token
negative, candidate và cập nhật loss, kể cả khi không có negative.

Sau từng stage, kiểm tra câu tự sinh raw: positive ít nhất 50%, nếu có negative
thì refusal ít nhất 75%. Đây chỉ là gate tiếp tục học, không phải chất lượng triển khai.
Nếu không đạt, dừng mà vẫn xuất comparison development và artifacts AI05.
Không tự tăng bước hoặc mở lượt retry. Giới hạn toàn lượt vẫn 300 optimizer steps.

## Không dùng bài copy làm thành tích QA

`stage-64-reading_copy.jsonl` được ghi rõ `auxiliary_task_only=true`; có metric
riêng để xem model đã học bài trích câu chưa. Không đưa bài copy vào development,
confirmation hoặc điều kiện thay baseline. Đáp án QA đầy đủ vẫn giữ nguyên.

## Phải vượt hai mốc trên cùng dữ liệu và scorer

Bundle chứa thêm candidate `latest.pt` v3.1, SHA256
`1c595d4213562b2263d7f3909961e9be047827950c82a1ce677cda34ca14559f`.
Checkpoint này chỉ dùng đánh giá, không làm đầu vào training.

Baseline, reference v3.1 và candidate đều được đo trên cùng development,
prompt cũ, nguồn đã khóa, scorer và hai nhánh raw/controlled. Candidate phải:

- Tăng số câu raw đúng và thực sự được trình bày kèm nguồn so với cả hai mốc.
- Có ít nhất một câu hội thoại raw đúng, kèm nguồn.
- Không giảm answerable, conversation, refusal, nguồn, citation, từng kind/facet,
  cặp đổi dữ kiện; không tăng lặp, trên real và replay, raw và controlled.
- Vượt cả hai mốc một lần nữa trên confirmation để được thay baseline.

Refusal tăng, controlled gain riêng hoặc teacher-forced accuracy tăng không đủ
để được chọn. Nếu không đạt, best.pt giữ/khôi phục nguyên byte checkpoint chuẩn.
Confirmation chỉ đánh giá candidate được development chọn; không tìm epoch khác.
Điều kiện này không chứng minh vượt mọi checkpoint cũ chưa được đo chung.

## AI05 bắt đầu bằng artifact đánh giá thực

`ai05-comparison.json` lưu baseline, reference, lịch sử candidate và quyết định
giữ/thay chuẩn. Các file teacher-forced bổ sung NLL và perplexity trên answer
tokens của development/confirmation, không tính prompt. Đây không phải perplexity
toàn corpus và không phải độ đúng khi tự sinh.

Factual accuracy khoa học vẫn null cho đến khi có review nội dung. Chưa kiểm thử
end-to-end Hybrid RAG; validation đã exposed, không dùng final test trong lượt này.
Không tự đánh dấu AI04 đạt chất lượng hay AI05 hoàn thành.

## Kiểm chứng và chạy

Đã thêm kiểm thử cho selection curriculum, phase boundaries, metadata quyền
train, raw-gain selection và failure branch xuất AI05. Chưa chạy pytest hoặc model
tại máy. Static preflight chạy tokenizer/encoder/sampler thật trên dữ liệu đã có;
không load checkpoint để inference hoặc training.

Lệnh kiểm thử để anh chạy:

```powershell
Set-Location 'D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training'
.\.venv\Scripts\python.exe -m pytest tests/test_value_learning.py tests/test_value_standard.py tests/test_evidence_value_focus.py tests/test_native_evidence_repair.py tests/test_source_protocol.py -q -p no:cacheprovider
```

Đóng gói lại từ input v2 bất biến và ZIP kết quả v3.1 đã review:

```powershell
.\scripts\prepare-value-standard.ps1 -FrozenBundle '.\artifacts\kaggle\stac-bot-value-standard-20261126T075940685571Z' -ReferenceArchive 'C:\Users\Duong\Downloads\STAC_BOT-value-standard-20261126T101956221731Z.zip'
```

Upload ZIP mới, Add Input, bật GPU rồi dùng RUN_KAGGLE_CELL.py đi kèm.
Cell nhận version `value-standard-tune-v4`, không dùng cell v3.1 cũ.
