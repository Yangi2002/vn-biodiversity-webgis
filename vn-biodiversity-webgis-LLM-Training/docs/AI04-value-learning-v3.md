# Value standard v3 — sửa lỗi có bằng chứng, giữ dữ liệu đối chiếu

> Bản upload hiện tại là **v3.1**, bundle
> `stac-bot-value-learning-20261126T101121276042Z.zip`.
> Đã sửa mất `partition/training_permitted` sau encode và bỏ confirmation của
> checkpoint latest không được development chọn. Preflight dùng encoder thật và
> tokenizer thật đã kiểm tra đủ 32 mẫu, 64 bước lấy mẫu, mỗi mẫu 16 lần, không load model.
> Bundle `091442710335Z` bên dưới là bản cũ có lỗi, không dùng để chạy Kaggle.
> Cell đi kèm bundle mới chọn đúng version `value-standard-tune-v3.1` và bundle ID mới.

Ngày 26/11/2026. Trạng thái: đã rà dữ liệu/tokenizer, sửa code và đóng gói;
chưa chạy pytest, inference hoặc training. Chưa có kết quả model mới.

## Phát hiện đã kiểm tra

Audit trên bundle input v2 `stac-bot-value-standard-20261126T075940685571Z`:

| Kiểm tra | Kết quả |
| --- | --- |
| Train / replay / probe / development / confirmation | 13.414 / 3.584 / 32 / 62 / 75 mẫu |
| Dịch nhãn, mask prompt/EOS, tokenizer roundtrip, ghép token train/generation | Không phát hiện lỗi trên các tập trên |
| Overflow context | 0 trên các tập trên |
| Gold nguồn thật bị chặn khi thêm question/history | 45 trước sửa, 0 sau sửa |
| Prompt giống hệt nhưng target khác | 24 nhóm; chỉ hai cách diễn đạt từ chối tương đương, không có hai sự kiện trái nhau |

Lỗi 45 gold nằm trong `resolve_from_names`: `mentions` từ chối tên dưới ba ký tự,
gồm Dà, Nụ và Vả. V4 nhận tên ngắn khi là chủ thể rõ trong mẫu câu hỏi/chuyển loài.
Không nới matcher chung để biến “công dụng” thành loài Công. Chuyển sang loài
không có trong catalog cũng không được quay về loài cũ từ history.
Không sửa đáp án hay snapshot để làm khớp guard. Kiểm tra này không chạy model.

Đây là lỗi ở khâu nhận diện/dẫn nguồn; **không giải thích toàn bộ kết quả raw
generation bằng 0**. Không kết luận Transformer hỏng attention hoặc mất gradient
khi chưa có phép đo đó.

## Code và cấu hình đã sửa

- Giữ checkpoint value-SFT `latest.pt`, SHA256
  `22439c43c6b7ce5898ad988272ded9ca557304334fb345b31bce0478167303f7`.
- Dùng prompt cũ. Từ input v2 chỉ gỡ `prompt_policy` ở row/model_input; giữ nguyên
  question, history, đoạn nguồn, số citation, đáp án, ID và membership của mọi tập.
  Không repack nguồn hoặc chọn lại probe. Hash trước/sau nằm trong manifest/freeze.
- 64 bước đầu: CE trung bình theo mẫu, chỉ học 32 mẫu train nhỏ. Bỏ KL, replay,
  margin và loss chống lặp ở giai đoạn này để quan sát riêng khả năng học đáp án.
- Duyệt hết 32 mẫu trước khi lặp; batch hiệu dụng 8 (microbatch 2, tích lũy 4),
  mỗi mẫu có đúng 16 lượt xuất hiện trong 64 bước. Không lấy mẫu có hoàn lại như v2.
- Learning rate giai đoạn nhỏ `5e-5`, bằng LR của lượt value-SFT gốc; giai đoạn
  lớn vẫn `1e-5`. Đây là cấu hình thử nghiệm có căn cứ lịch sử, **không phải LR tối ưu đã được chứng minh**.
- Sau 64 bước vẫn yêu cầu raw QA đạt ít nhất 50% và refusal ít nhất 75%, cùng
  điều kiện tiến bộ/giữ mức baseline đã đạt như trước. Gate này không phải chuẩn triển khai.
- Chỉ sau gate mới encode train lớn, tạo donor margin và đo development baseline/candidate.
  Nếu qua gate, các bước còn lại dùng replay, KL, margin và chống lặp như trước;
  tổng tối đa vẫn 300 bước. Không tự thêm lượt chạy.
- Chỉ đo confirmation khi có candidate vượt development. Chấm baseline và
  candidate cùng prompt, dữ liệu, scorer v4 và raw/controlled; không so trực tiếp
  điểm v3 với con số cũ chấm bằng scorer v3.
- Nếu candidate không vượt chuẩn, `best.pt` giữ/khôi phục nguyên byte bản chuẩn.
  Không thay model phục vụ, không coi benchmark tổng hợp là factual accuracy.

## Bằng chứng runtime sẽ xuất khi anh chạy

- `baseline-teacher-forced.json`, `warmup-teacher-forced.json`: NLL, độ đúng token,
  token đầu tiên, EOS, vị trí/token sai đầu tiên cho từng mẫu. Dùng gold prefix;
  tuyệt đối không coi đây là độ đúng khi model tự sinh.
- `baseline-train-probe.jsonl`, `warmup-train-probe.jsonl`: câu tự sinh raw/controlled,
  điểm nội dung và presentation thực sự có nguồn.
- `optimizer-diagnostics.jsonl`: loss, LR, gradient từng block, norm trước clip,
  độ thay đổi thật của ma trận attention đầu sau optimizer update.
- `warmup-exposure.json`: lượt xuất hiện của từng mẫu; phải đủ 32 mẫu, mỗi mẫu 16 lần.
- Nếu chưa học được: giữ candidate để review, xuất các bằng chứng trên; không chạy
  development/confirmation hoặc train lớn. Các trường chưa đo là `null`, không là điểm 0.

Nếu CE không giảm dù gradient và cập nhật trọng số có thật, đó là bằng chứng cần
điều tra tối ưu. Nếu gold-prefix accuracy cao mà tự sinh thấp, cần xem token sai
đầu tiên và độ lệch khi tự sinh. Nếu học train được nhưng development kém, mới có
căn cứ điều tra tổng quát hóa. Các khả năng này chưa được xác định trong lượt hiện tại.

## Kiểm chứng và file bàn giao

Đã chạy audit dữ liệu/tokenizer, phân tích cú pháp Python, kiểm tra hash ZIP và
runtime freeze. Đã bổ sung pytest cho tên ngắn, đổi sang loài không có trong nguồn,
duyệt đủ mẫu, chấm token/EOS, gradient đứt và nhánh warmup thất bại không gọi held-out.
**Chưa chạy các test này**, theo yêu cầu để anh tự chạy lệnh kiểm thử/model.

Bundle:
`artifacts/kaggle/stac-bot-value-learning-20261126T091442710335Z.zip`.
Cell tương ứng nằm trong thư mục cùng tên, file `RUN_KAGGLE_CELL.py`.
Static verify: 105/105 file hash khớp, 91 file Python parse được; checkpoint đúng hash chuẩn.
Đây là kiểm tra toàn vẹn, không xác nhận runtime hoặc model đã tốt hơn.

Lệnh kiểm thử trước khi dùng GPU:

```powershell
Set-Location 'D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training'
.\.venv\Scripts\python.exe -m pytest tests/test_value_learning.py tests/test_value_standard.py tests/test_evidence_value_focus.py tests/test_native_evidence_repair.py tests/test_source_protocol.py -q -p no:cacheprovider
```

Chỉ khi test pass, upload ZIP, gắn Input và dùng đúng cell đi kèm. Cell v2 cũ
không dùng cho bundle này. Không cần chạy lại pretraining.

Lệnh tái đóng gói từ input đóng băng, không load model:

```powershell
.\scripts\prepare-value-standard.ps1 -FrozenBundle '.\artifacts\kaggle\stac-bot-value-standard-20261126T075940685571Z'
```

CLI cũ `-ResearchArchive/-DataBundle/-MaxSteps` được thay bằng `-FrozenBundle`
để không tái chia hoặc tái đóng gói nguồn theo prompt khác. Bundle v2 gốc giữ nguyên.

Audit trước/sau: `artifacts/evaluation/value-input-audit-before-20261126.json`
và `value-input-audit-after-20261126.json`. Việc chưa có checkpoint tốt hơn phải
được ghi đúng trạng thái; không dùng sửa guard để tuyên bố model đã học tốt hơn.
