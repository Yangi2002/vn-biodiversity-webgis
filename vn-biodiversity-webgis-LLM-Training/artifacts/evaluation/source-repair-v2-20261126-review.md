# Review kỹ source-repair v2 — 26/11/2026

Input: `C:/Users/Duong/Downloads/STAC_BOT-source-repair-20261126T040506027093Z.zip` và log người dùng cung cấp.

**Kết luận: chưa có cải thiện có ý nghĩa ở khả năng trả lời từ evidence, chưa đạt 80%; dừng lặp lại lượt SFT lớn cùng cách tạo dữ liệu này.** Có giảm loss và tăng nhẹ từ chối trên cùng bộ confirmation, nhưng câu trả lời vẫn lặp, sai thuộc tính hoặc từ chối dù nguồn đủ. AI04 chưa hoàn thành yêu cầu chất lượng. Không có bằng chứng để dự đoán thêm bao nhiêu epoch hoặc thời gian sẽ đạt.

## Checkpoint và tính nhất quán

- Kiểm tra toàn bộ **102 mục checksum**, không có mục thiếu/sai hash. Chỉ đọc archive/log và thống kê predictions; không chạy model, inference mới, test hoặc training.
- Warm start: latest.pt của source-repair trước, SHA256 `73989bf511aa12d672063bef95d57e6a482d2226df11225788d3d83458cab1de`, parent step 846.
- Lượt mới chạy 2 epochs, thêm 846 optimizer steps. Latest mới SHA256 `fd2bd42d20ebe827fdd52f0e2a7aecf90801846f9181ab3c089aef5fc4b46cb8`.
- **Review model mới dựa trên latest predictions**, không dùng best để giả định model mới không tiến bộ.
- Best epoch = 0, baseline_selected = true. Best SHA256 `e9369ce85163f7d0906e31c3611756b1634e428b7f5b6685bbac34a3afd93366` là trọng số đầu vào được lưu lại với metadata lượt mới. Cả 603 raw answers và score của selected confirmation giống baseline; hai file khác checksum vì có checkpoint hash khác trong từng record.
- Quy tắc chọn checkpoint v2 làm đúng nhiệm vụ: không chọn candidate chỉ nhờ tăng từ chối khi chưa có tiến bộ đọc–trả lời.
- Giữ đủ 138 parent validation: 118 câu có thể trả lời và 20 từ chối gốc. Đếm lại 20 ca từ chối xuất hiện đúng một lần; ID/câu hỏi/approved_answer khớp snapshot gốc. Coverage hoàn chỉnh, không quarantine validation. Không có cờ source_extract_verified=true trên model_refused=true trong các predictions confirmation đã đối chiếu.

## So sánh công bằng trong cùng lượt

Confirmation có 603 biến thể thuộc 66 parent có thể trả lời và 9 ca từ chối gốc. Các biến thể không phải 603 câu hỏi độc lập. Đối chiếu **baseline và latest trên cùng prompts**:

| Chỉ tiêu confirmation | Warm-start baseline | Latest mới |
| --- | ---: | ---: |
| Câu có đủ evidence vượt whole-reference proxy | 0/330 | 0/330 |
| Hội thoại có đủ evidence vượt proxy (tập con của 330) | 0/198 | 0/198 |
| Từ chối đúng, gồm cả negative nhân tạo | 98/273 (35,90%) | 111/273 (40,66%) |
| Từ chối gốc | 3/9 | 5/9 |
| Citation number khớp reference trên câu có thể trả lời | 175/330 | 170/330 |
| Có claim trích nguồn vượt kiểm tra literal | 1/330 | 0/330 |
| Từ chối dù có đủ evidence | 52/330 | 47/330 |

Trên development: 0/260 câu có thể trả lời và 0/156 hội thoại ở baseline, epoch 1, epoch 2. Từ chối tăng 149/219 → 165/219 → 162/219. Tổng 20 ca từ chối gốc của hai subset: baseline 7/20, latest 8/20.

Trên toàn bộ 590 positive variants của development + confirmation:

- Whole-reference pass vẫn 0 → 0; literal supported extract vẫn 1 → 1.
- Citation number match 321 → 323, không phải citation support accuracy.
- Refusal trên positive 99 → 105.
- Câu lặp một cụm 4 từ ít nhất 3 lần: **195/590 (33,05%) → 214/590 (36,27%)**. Đây là diagnostic tính lại từ raw answers, không phải tỷ lệ hallucination đã review.
- Một literal extract của latest là “Việt Nam. [1]” khi hỏi phân bố Bướm hổ đuôi nhỏ: đúng một mẩu nguồn nhưng bỏ toàn bộ thông tin phân bố còn lại, nên chưa đạt complete reference. Không gọi đây là 0% mọi kiến thức, cũng không coi một mẩu đúng là câu trả lời đầy đủ.

## So với ZIP trước: tránh so sai do dữ liệu đổi

V2 đã giữ lại original refusals, đổi nhóm source-disjoint và thay donor ở nhiều fixtures. Không thể lấy 69% từ chối của confirmation v1 so thẳng với 40,66% v2 rồi kết luận thuần túy model kém đi.

Đã ghép prompts bằng đúng các trường render vào model: question, history role/content, evidence number/title/content. Có **482 prompt trùng** giữa old-latest predictions và current-baseline predictions; **0 raw answer thay đổi**. Trong đó 242 prompt có thể trả lời. Điều này xác nhận warm start nhất quán trên phần đối chiếu, không phải vô tình đánh giá một model khác. Thay đổi donor/partition giải thích vì sao điểm tổng baseline v2 khác điểm cũ dù checkpoint giống nhau.

## Đọc câu trả lời thực tế

1. **Ba bét lông:** nguồn mô tả cây ưa sáng, sinh trưởng nhanh, yêu cầu đất và tái sinh bằng hạt. Latest vẫn lặp “Cây ưa sáng…” đến token limit, xen các mẩu khác; không trả lời đủ.
2. **Chiền chiện núi:** nguồn có kích thước 15–18 cm, cơ thể xám vàng nhạt, cánh hung nâu. Latest sinh “Chim trưởng thành thành Trán và cổ, các lông cánh trước mắt…”; không khớp thông tin cần trả lời.
3. **Liu điu chỉ xanh:** latest sinh “Sống trong các khu rừng thường xanh núi cao. [1]”. Có vẻ hợp chủ đề hơn câu vô nghĩa về “độ cao từ tháng 4”, nhưng thiếu độ cao 200–1.450 m, sinh sản và không có kiểm chứng rằng câu khái quát này đủ đúng/đủ ý. Không đánh đồng đổi câu chữ với đã học được trích nguồn.
4. **Diều ăn ong:** model sinh “Cây mọc ở các tỉnh…” rồi lặp địa danh cho một loài chim, dù evidence có danh sách phân bố cụ thể.
5. **Yểng/Cò bợ:** model từ chối dù nguồn đã có nơi phân bố.
6. **Cá chìa vôi không vây đuôi:** mở đầu “Có giá trị khoa học, thẩm mỹ” đúng một phần, nhưng tiếp tục lặp và sinh “sinh viên/nghiên cứu/tập tính” không tạo thành câu trả lời bám nguồn hoàn chỉnh.
7. **Sai loài:** hỏi về Chiền chiện núi nhưng evidence là Ba bét lông, latest vẫn sinh “Cây ưa sáng…” thay vì từ chối. Citation [1] tồn tại không chứng minh nó hỗ trợ câu hỏi về đúng loài.

Latest confirmation có 32 prompt vượt context, 11 generation chạm context limit và 147 chạm token limit. Những lỗi này được giữ trong predictions. Chúng làm giảm khả năng đáp ứng, nhưng không giải thích hết 0/330 ở những câu ngắn còn lại.

## Phát hiện quan trọng: negative donor gần như cố định

Trong code make_examples, donor được lấy bằng record đầu tiên có entity khác (`next(...)`). Audit dữ liệu thực tế:

| Tập / wrong_entity | Nguồn lặp chính | Số mẫu dùng nguồn đó | Latest từ chối đúng |
| --- | --- | ---: | ---: |
| Train | Ong palpoteleia emessa — distribution | 1.046/1.048 | Chưa đo generation train cho latest |
| Development | Bào ngư hình bầu dục — identification | 51/52 | 51/51 cho donor này |
| Confirmation | Ba bét lông — biology_ecology | 65/66 | 0/65 cho donor này |

Train chỉ có hai document được dùng làm donor wrong_entity. Sự đa dạng 1.048 mẫu chỉ là nhiều câu hỏi ghép với gần như cùng một nguồn sai. Đây là **lỗi thiết kế dữ liệu của pipeline đã chuẩn bị**, không phải lỗi người dùng chạy Kaggle. Nó tạo đường tắt theo một đoạn nguồn và không kiểm tra tốt khả năng so entity/intent. Development refusal cao không chứng minh khả năng từ chối tổng quát. Quan sát này gợi ý một nguyên nhân, chưa chứng minh đây là nguyên nhân duy nhất của lỗi sinh đáp án.

Donor cần được phân bố trên nhiều entity/document, có negative cùng facet nhưng sai entity, và cùng entity nhưng sai facet; giữ độ dài/style tương đương để tránh phân loại chỉ theo hình thức. Việc tạo fixtures phải deterministic, có audit tần suất donor và đóng băng bộ đánh giá trước lượt train. Không tiếp tục cùng bộ donor hiện tại rồi kỳ vọng thêm epoch sẽ khắc phục.

## Reference chưa hoàn toàn hợp lệ

Original validation `qa-33010c21154e73786af2`, câu “Hãy mô tả tổng quan về Re bạc.” có approved_answer:

> Phùng Mỹ Trung, Phạm Văn Thế – Web Admin. Documentation and reference sources 003 Tin mới cập nhật Vòng tròn khép kín đầy ma mị trong thế giới tự nhiên ! [1]

Đây là footer/tin liên quan bị crawler thu vào, không phải mô tả sinh học. Bộ validation có **1 parent** như vậy, tạo thành 5 positive variants; development description chỉ có parent này. Không được dùng nó để chứng nhận trả lời sinh học hoặc chỉnh model cho khớp footer.

Quét các marker cụ thể trên (`Web Admin`, `Documentation and reference sources`, `Tin mới cập nhật`, `Vòng tròn khép kín`) thấy **0 positive training targets** và 0 positive training variants có evidence chứa marker đó. Vì vậy không có cơ sở quy toàn bộ lỗi model cho footer trong train. Phát hiện xác nhận một reference đánh giá sai, cần sửa bằng nguồn hợp lệ hoặc quarantine có lý do, không xóa chỉ vì model trả lời sai. Kể cả sửa 5 variants này, phần lớn kết quả 0 vẫn còn; đây không phải lời giải thích cho toàn bộ thất bại.

## Loss, train probe và chẩn đoán

Train answer loss 2,6446 → 2,5245; development answer loss 2,9910 → 2,9794. Hàm loss dùng teacher forcing: token trước của đáp án chuẩn đã được cung cấp khi dự đoán token tiếp. Khi tự sinh, model phải dùng chính token nó vừa sinh; loss giảm không bảo đảm không lặp hoặc trích đúng đoạn nguồn.

Không đủ bằng chứng để gán nhãn overfit/underfit một cách dứt khoát. Khoảng cách train/development loss tăng, nhưng generation đúng vẫn bằng 0 trên các tập giữ riêng; phải đo generation của latest trên train để phân biệt chưa học được cơ chế tác vụ với thiếu tổng quát hóa.

Feedback queue có 20 lỗi trên 20 positive của probe train nhỏ, **nhưng queue được tạo sau khi load best epoch 0**. Checkpoint hash trong queue là selected `e936...`, không phải latest `fd2b...`. Do đó không dùng queue này để kết luận latest chưa học được chính tập train. Đây là giới hạn diagnostic hiện có, không có nghĩa nó làm sai con số latest confirmation.

## Quyết định và điểm dừng

1. Không chốt AI04 đạt chất lượng; giữ best/latest và toàn bộ input/output artifacts. Ba lỗi chấm/chọn checkpoint/coverage trước đã được sửa, nhưng việc đó không tự cải thiện trọng số sinh câu trả lời.
2. Dừng việc lặp thêm 2 epochs trên cùng pipeline. Không có accuracy trend dương để dự báo số epoch/thời gian đạt 80%.
3. Bước đầu tiên tiếp theo nên là **diagnostic generation của latest.pt trên một tập train nhỏ đã kiểm tra nguồn**, không phải một lượt training lớn nữa. Nếu không trả lời được chính mẫu train ngắn, kiểm tra mục tiêu đọc–sao chép, encoding và năng lực mô hình; nếu train tốt mà held-out kém, xử lý tổng quát hóa và thiết kế dữ liệu.
4. Sửa donor cố định và reference Re bạc; áp dụng quy tắc chất lượng trên toàn tập, audit rồi đóng băng lại. Không bỏ ca khó để nâng điểm. Bộ đánh giá đã được xem nhiều lần, không gọi là final test độc lập.
5. Với yêu cầu đúng nguồn và ngân sách giới hạn, một hướng cần cân nhắc là native Transformer chọn câu/span trong evidence rồi gắn citation–URL từ metadata. Đây là thay mục tiêu học cần đánh giá riêng, chưa triển khai trong review này và không có bảo đảm 80%. Không lấy đoạn do chương trình trích sẵn để tuyên bố model đã sinh câu trả lời đúng.

Regression, Random Forest và NDVI là các nhánh có thể làm tiếp trong khi AI04 giữ trạng thái chưa hoàn thành; không cần buộc các nhánh đó chờ một model sinh văn bản đạt chất lượng. Review này không triển khai các thuật toán khác hoặc tự mở lượt training tiếp theo.
