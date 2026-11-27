# AI05 — đánh giá model đã train

AI04 chưa hoàn thành yêu cầu chất lượng: đã thực hiện pretraining/SFT nhưng đang sửa khả năng bám nguồn thật. AI05 đã có lượt đánh giá tự động; chưa kết luận đủ chất lượng phục vụ người dùng. Hướng sửa hiện tại được ghi trong `AI04-source-repair.md`.

## Chuẩn bị tại máy

Không cần ZIP curriculum cũ: ZIP value-SFT hiện tại chứa `latest.pt` mới và `best.pt` ở step 0 giữ nguyên trọng số curriculum chuẩn. Script kiểm tra checksum, lineage và trạng thái `baseline_selected=true`, `best_step=0` trước khi dùng baseline này. Nếu một lượt khác đã chọn checkpoint mới, phải cung cấp riêng `-BaselineArchive` là ZIP curriculum chuẩn.

Chạy PowerShell tại thư mục LLM-Training:

```powershell
Set-Location 'D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training'
.\scripts\prepare-ai05-evaluation.ps1 -CandidateArchive 'C:\Users\Duong\Downloads\STAC_BOT-evidence-value-sft-20261125T074938224172Z.zip'
```

Script chỉ chuẩn bị một ZIP dưới `artifacts/kaggle/stac-bot-ai05-*.zip`, chứa cả hai checkpoint, tokenizer, cấu hình, code và dữ liệu validation. Không train hoặc chạy inference tại máy. Không đóng gói bộ final test. Nếu Python ở môi trường khác, truyền `-Python` với đường dẫn `python.exe` đang dùng.

Kiểm thử code riêng, do người dùng chạy nếu môi trường đã có pytest:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_ai05_evaluation.py -q -p no:cacheprovider
```

## Kaggle: thay một cell

Upload ZIP mới thành một dataset, Add Input, bật GPU. Mở file `RUN_KAGGLE_CELL.py` ở thư mục bundle vừa được tạo, dán toàn bộ nội dung thay cell chạy model cũ và chạy riêng cell đó. Không chạy các cell training trước đó. Dataset đã chứa trọng số, không cần gắn dataset kết quả cũ.

Cell chỉ đánh giá với greedy decoding giống nhau cho hai model; không bật chống lặp hoặc thay câu trả lời bằng guard để tăng điểm. Có thể chạy lại an toàn vì mỗi output mang timestamp mới. Environment chỉ tồn tại trong hàm, không in token phiên. Nếu dùng runpy, gán kết quả vào `_`.

## Kết quả và giới hạn

- `ai05-summary.json`: so sánh raw `latest.pt` với baseline, delta số câu đúng và số cặp đổi evidence đúng cả hai phía.
- `baseline-metrics.json`, `candidate-metrics.json`: conditional answer-token loss/perplexity, từ chối, câu hỏi tiếp, đổi loài, trích dẫn và lặp. Loss chỉ tính token đáp án, dùng cùng reference cho hai model. Ghi rõ câu bị loại vì vượt context.
- `*-validation-predictions.jsonl`, `*-assessment-predictions.jsonl`: bộ 576/576 câu mô phỏng được tái tạo và kiểm tra hash khớp phiên trước. Assessment đã từng được xem, chỉ là so sánh cố định, không phải final test độc lập.
- `*-exposed-regression-predictions.jsonl`: 17 kiểm thử cũ, không phải dữ liệu mới.
- `*-real-validation-predictions.jsonl`: nguồn thật được cung cấp sẵn. `*-real-retrieved-predictions.jsonl`: nguồn được entity/section + BM25 chọn từ validation corpus. Nguồn thật là snapshot lưu trong dự án, chưa xác minh URL trực tiếp.
- `retrieval/manifest.json`, `retrieval-reference-coverage.jsonl`: provenance và độ phủ document tham chiếu sau khi retrieval. Truncated prefix có thể mất thông tin dù đúng document; độ phủ document không chứng minh đoạn trả lời có đủ evidence.
- `input-manifest.json`, `checksums.json`: checksum checkpoint, dữ liệu, code và artifacts. Checkpoint giữ trong ZIP input; ZIP output lưu metrics/predictions và tham chiếu checksum, không nhân đôi trọng số.

Factual accuracy, groundedness, citation support và hallucination của nguồn thật để `null` chờ review. Điểm khớp từ và citation number chỉ là chẩn đoán tự động; không đại diện độ đúng khoa học. Review trường `review` bằng `true/false/null`; giữ nguyên câu trả lời/evidence/checkpoint hash. Có thể tổng hợp bằng module có sẵn:

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.assistant.evaluation.score_native_transformer --reviewed-predictions '<file-da-review.jsonl>' --output '<bao-cao-moi.json>'
```

Chỉ kết luận AI05 sau khi xem kết quả so sánh và review nguồn thật. Embedding/pgvector/reranker Hybrid RAG, ảnh đúng loài và bộ nhớ phiên trong ứng dụng còn phải kiểm thử tích hợp riêng; lượt này ghi rõ chưa kiểm thử. Không tự chọn model, không tự chuyển sang triển khai, không tự tăng epoch.
