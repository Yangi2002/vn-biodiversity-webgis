# Review source-repair — 26/11/2026

Archive: `C:/Users/Duong/Downloads/STAC_BOT-source-repair-20261125T094708269582Z.zip`.

**Kết luận: chưa đạt mục tiêu 80%; AI04 chưa hoàn thành.** Có tiến bộ rõ ở từ chối so với value-SFT nguồn, nhưng chưa chứng minh khả năng đọc–trả lời có dẫn chứng từ nguồn thật. Không nên tiếp tục cùng cấu hình chỉ bằng cách tăng epoch.

## Tính nhất quán

- Đã đọc archive và kiểm tra toàn bộ 101 mục trong checksums.json: không có file thiếu hoặc hash sai. Không chạy lại model, training hay pytest.
- Bắt đầu từ value-SFT latest.pt step 600, SHA256 `22439c43c6b7ce5898ad988272ded9ca557304334fb345b31bce0478167303f7`.
- Huấn luyện 2 epochs, 846 optimizer steps. Best được chọn ở epoch 1 (step 423 của lượt repair).
- Latest SHA256: `73989bf511aa12d672063bef95d57e6a482d2226df11225788d3d83458cab1de`.
- Best SHA256: `3c244afd093da6abb8beed8cf9aa261571bac6b6dfb571d726225954c29b163e`.
- Hai file confirmation đều có đủ 603 ID duy nhất và một checkpoint hash khớp summary. Bộ chấm dùng raw model answer, không thay bằng câu guard.
- Cache audit trong log báo prefill/decode khớp ordinary forward ở tolerance 1e-4. Đây là preflight trong lượt chạy, không phải benchmark tốc độ hay bằng chứng chất lượng.

## Kết quả confirmation

| Chỉ tiêu | Baseline value-SFT | Best epoch 1 | Latest epoch 2 |
| --- | ---: | ---: | ---: |
| Câu đủ evidence đạt whole-reference proxy | 0/335 | 0/335 | 0/335 |
| Hội thoại đạt proxy, là tập con của câu đủ evidence | 0/201 | 0/201 | 0/201 |
| Từ chối đúng trên negative tự tạo | 46/268 (17,16%) | 185/268 (69,03%) | 183/268 (68,28%) |
| Tổng task pass, gồm câu từ chối | 46/603 | 185/603 | 183/603 |
| Proxy acceptance | Không | Không | Không |

0/335 là tỷ lệ vượt bộ chấm yêu cầu khớp toàn bộ đáp án trích dẫn được lưu; không phải một phép đo factual accuracy toàn tập đã review. Tuy nhiên, đối chiếu thực tế cũng thấy lỗi nghiêm trọng, nên chưa có cơ sở cho rằng model gần đạt 80% nhưng chỉ bị chấm quá chặt.

Ở development, cả baseline, epoch 1 và epoch 2 đều có 0/255 câu trả lời và 0/153 hội thoại đạt proxy. Từ chối tăng từ 38/204 lên 87/204 ở epoch 1 rồi 80/204 ở epoch 2.

Train answer loss giảm 3,1523 → 2,7363; development loss giảm nhẹ 3,1464 → 3,1010. Teacher-forced loss giảm chưa chuyển thành khả năng sinh đáp án bám nguồn. Trên probe 32 dòng đầu train của selected model, có 20 positive; cả 20 đều xuất hiện trong feedback error queue. Đây là probe nhỏ có thiên lệch thứ tự, không đại diện toàn bộ train, nhưng chưa chứng minh model học được ngay trên những ví dụ đã dùng huấn luyện.

## Đọc câu trả lời thực tế

- Bào ngư hình bầu dục: nguồn có thông tin vỏ dài khoảng 70 mm, màu xanh sẫm. Model từ chối ở direct/followup dù có evidence; ở distractor có đoạn lặp “có vỏ màu nâu”.
- Ba bét lông: thay vì trích đặc điểm cây ưa sáng, sinh trưởng nhanh, tái sinh bằng hạt, model lặp “Cây ưa sáng” đến giới hạn token và thêm chịu bóng/chịu hạn không được đoạn nguồn hỗ trợ.
- Chiền chiện núi: sinh “Chim trưởng thành thành thành Bộ lông cánh trắng...” trong khi nguồn mô tả cơ thể xám vàng nhạt và cánh hung nâu.
- Liu điu chỉ xanh: sinh “Loài này có độ cao từ tháng 4. [1]”, ghép đại lượng độ cao với thời gian, không khớp nguồn về độ cao 200–1.450 m và sinh sản.
- Bướm hổ vằn: sinh sống ở rừng thường xanh núi cao, không được đoạn nguồn đang đưa hỗ trợ; nguồn mô tả ưa chỗ trống và sáng.

Latest có 69/335 câu đủ evidence nhưng từ chối canonical; best có 76/335. Lỗi không chỉ nằm ở câu trả lời quá dài so với reference, mà gồm từ chối sai, lặp, sai thuộc tính và ghép câu vô nghĩa.

Latest confirmation có 31 prompt vượt context, 10 generation chạm context limit, 56 chạm token limit. Các trường hợp này vẫn được lưu trong predictions. Manifest còn ghi 39 reference vượt context nếu tính cả prompt lẫn đáp án; đây là điều kiện khác với 31 prompt tự nó đã vượt context. Không loại tất cả lỗi context cũng không thể giải thích 0/335 ở những câu còn lại.

## Citation, URL và giới hạn guard

- Latest có citation number khớp reference ở 183/335 câu đủ evidence; best là 169/335. Đây không phải tỷ lệ dẫn chứng hỗ trợ nội dung.
- Trong positive confirmation, chỉ 1 câu latest được presentation check chấp nhận như câu trả lời có nội dung; best là 0. Câu latest đó là “Tình trạng: Đề nghị biện pháp bảo vệ. [1]”, lấy một mẩu biện pháp rồi gán nhãn tình trạng. Nó cũng chưa đạt whole-reference proxy và không chứng minh factual correctness.
- URL được lấy từ metadata của các source được chọn. Chưa xác minh URL trực tiếp, chưa crawl hoặc bổ sung bài báo; không thể coi source URL hiện diện là đã có trích dẫn khoa học đúng.

## Ba vấn đề trong code đánh giá/chọn checkpoint cần sửa

1. **Chọn best chỉ nhờ tăng từ chối.** Trong source_repair_training.py được đóng gói, rank so lần lượt answerable, conversation rồi refusal. Nếu hai số đầu cùng 0, chỉ tăng refusal cũng làm rank cao hơn và được eligible. Điều này giải thích best_epoch=1; nó không có nghĩa best đã trả lời tốt hơn. Nếu mục tiêu là phục hồi đọc nguồn, phải có điều kiện cải thiện answerable/conversation riêng và không gọi checkpoint đạt chỉ vì refusal tăng.
2. **source_extract_verified bị gắn true cho canonical refusal.** source_response coi một câu từ chối đúng format là accepted; score_prediction chuyển accepted thành source_extract_verified. Latest có 70 cờ true trong positive, nhưng 69 là câu từ chối, chỉ 1 là nội dung. Task_pass vẫn false nhờ điều kiện khác, nên số 0/335 không bị nâng sai; riêng tên/cách tính chỉ số này gây hiểu nhầm và cần tách refusal khỏi verified claim.
3. **Bỏ 20 câu từ chối gốc.** Validation review gốc có 138 dòng, trong đó 20 should_abstain=true. Hash file local hiện tại khớp source_review_inputs.validation trong archive. make_examples bỏ các dòng should_abstain, nên chỉ 118 câu có thể trả lời tạo thành 51 + 67 parent, mỗi parent 9 biến thể. 268 negative confirmation là ca tự tạo, không phải toàn bộ ca từ chối gốc. validation_quarantine_rows=0 vì các dòng này bị skip sau screening, không vào queue. Cần giữ nguyên 20 dòng gốc và ghi coverage trước khi chốt bộ đánh giá.

## Quyết định

Giữ best/latest và artifacts để nghiên cứu. Chưa thay model phục vụ hoặc tự duyệt feedback. Không kết luận 80%, không đánh dấu AI04 hoàn thành. Có dấu hiệu model chưa học được tác vụ sinh câu trả lời theo evidence, kể cả trong probe train nhỏ; chưa đủ cơ sở quy mọi lỗi cho overfit hoặc khẳng định thêm epochs sẽ giải quyết.

Ưu tiên tiếp theo là sửa ba vấn đề của bộ đánh giá/chọn checkpoint và đối chiếu khả năng đọc–sao chép một tập nhỏ đã kiểm tra nguồn trước khi chi thêm GPU cho một lượt lớn. Nếu thử cơ chế extractive/span selection để hạn chế bịa, phải báo riêng kết quả Transformer chọn đoạn và kết quả hệ thống trình bày; không tính đoạn do chương trình trích sẵn là thành công sinh câu trả lời tự do của model.

Review này chỉ đọc artifacts, kiểm tra hash/thống kê đã lưu và đối chiếu các ví dụ nêu trên. Không sửa code training, không chạy inference hoặc đóng gói lại trong lượt review.
