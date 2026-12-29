# IR-GEE

Thu thập thống kê môi trường theo tháng trên lưới phủ ranh Việt Nam đang lưu trong `gee_boundaries`. Lưới mặc định 20 km, cắt theo đất liền và đảo trong ranh của WebGIS. Dữ liệu là thống kê theo ô và độ phân giải nguồn. Với một điểm ghi nhận, truy vấn lấy ô chứa điểm. Mỗi ô vẫn có thể thiếu một biến hoặc một tháng khi nguồn thiếu pixel, thiếu ảnh hoặc chưa đủ kỳ.

## Chạy trong PowerShell

Mở PowerShell ở thư mục `vn-biodiversity-webgis-LLM-Training`. Dùng môi trường Python hiện có. Nếu thiếu Earth Engine API hoặc chưa xác thực, chạy các lệnh tương ứng:

```powershell
.\.venv\Scripts\python.exe -m pip install earthengine-api "psycopg[binary]>=3.2,<4"
.\.venv\Scripts\earthengine.exe authenticate
```

Đồng bộ lịch sử từ tháng 04/2017 tới hết tháng đã kết thúc gần nhất. Lệnh chia theo năm, nhập mỗi lượt sau khi thu xong và tiếp tục các lô còn thiếu khi chạy lại. Có thể truyền `--start 2024-01` để ưu tiên 2024–2026. `--end` là tháng loại trừ. Lượt toàn quốc chạy nhiều truy vấn và phụ thuộc hạn mức Earth Engine.

```powershell
.\.venv\Scripts\python.exe -X utf8 .\IR-GEE\ir_gee_history.py sync --project vn-creature-biodiversity
```

Tháng đầu của chuỗi được chọn theo Sentinel-2 Surface Reflectance. Sentinel-2 cảnh báo độ phủ 2017–2018 còn thiếu. Các bộ nguồn có lịch cập nhật riêng, nên tháng đã kết thúc vẫn có thể có ô hoặc biến thiếu. Có thể thu lại một tháng sau khi nguồn cập nhật, ví dụ bằng `sync --project vn-creature-biodiversity --start 2026-11 --end 2026-12 --revision bo-sung-01`. Lệnh thêm lượt riêng để giữ lịch sử các lần thu. [Sentinel-2 Surface Reflectance](https://developers.google.com/earth-engine/datasets/catalog/COPERNICUS_S2_SR_HARMONIZED) · [ERA5-Land Monthly](https://developers.google.com/earth-engine/datasets/catalog/ECMWF_ERA5_LAND_MONTHLY_AGGR)

Để lấy chuỗi tháng phục vụ dự đoán, truy vấn tất cả các lượt đã nhập của cùng kích thước lưới. Với cùng ô, biến, nguồn và tháng, lệnh ưu tiên giá trị có dữ liệu rồi đến lượt thu mới nhất. Kết quả giữ giá trị thiếu là `null` và ghi riêng các tháng chưa nhập.

```powershell
.\.venv\Scripts\python.exe -X utf8 .\IR-GEE\ir_gee_history.py history --species plant_db_vn:PLANT-VN-00799 --start 2019-01
```

### Chạy từng kỳ

Dùng lại đúng lệnh `collect` để tiếp tục các lô còn thiếu.

```powershell
.\.venv\Scripts\python.exe -X utf8 .\IR-GEE\ir_gee.py collect --project vn-creature-biodiversity --start 2024-01 --end 2025-01 --run .\IR-GEE\runs\vn-2024
.\.venv\Scripts\python.exe -X utf8 .\IR-GEE\ir_gee.py import --run .\IR-GEE\runs\vn-2024
```

Đổi `--run` khi đổi khoảng thời gian, kích thước ô hoặc project. Sau khi sửa mã thu thập, lượt đã lưu kết quả cần thư mục mới. Lượt chưa lưu lô nào dùng lại lưới đã tạo. Nếu tiến trình bị tắt cưỡng bức, xác nhận tiến trình đã dừng rồi xóa riêng file `.collect.lock` trong thư mục lượt đó trước khi chạy tiếp.

## Kiểm tra và truy vấn

```powershell
.\.venv\Scripts\python.exe -X utf8 .\IR-GEE\ir_gee.py check --run .\IR-GEE\runs\vn-2024
.\.venv\Scripts\python.exe -X utf8 .\IR-GEE\ir_gee.py query --species plant_db_vn:PLANT-VN-00799 --month 2024-11
.\.venv\Scripts\python.exe -X utf8 .\IR-GEE\ir_gee.py query --point 13.960139 108.756944 --month 2024-11
```

`collect` giữ từng lô có checksum dưới `batches/` và xuất `environmental-evidence.jsonl`, `plan.json`, `manifest.json`. Manifest đếm ô có số liệu theo nguồn, kỳ và biến. Số đo thiếu giữ `null`. `import` dùng .env của API và bộ nhập PostgreSQL hiện có, kiểm tra hash trước khi ghi. Các lượt cũ được giữ nguyên. `query` đọc những ô chứa tọa độ từ lượt IR-GEE đã nhập và trả giá trị, kỳ, nguồn lẫn trạng thái thiếu. Nếu bỏ `--month`, truy vấn chọn kỳ có số liệu gần nhất cho từng biến.

| Nguồn | Kết quả |
| --- | --- |
| Sentinel-2 | NDVI lọc mây, lấy mẫu trên lưới phân tích 100 m |
| Dynamic World | Xác suất và tỷ lệ chín lớp phủ, lấy mẫu trên lưới phân tích 100 m |
| CHIRPS | Mưa tháng từ đủ sáu pentad trên lưới gốc |
| ERA5-Land Monthly | Nhiệt độ không khí 2 m, nhiệt độ và ẩm đất 0–7 cm, giáng thủy |
| ERA5-Land Hourly | Độ ẩm tương đối 2 m, tính từ nhiệt độ và điểm sương từng giờ rồi lấy trung bình tháng trên lưới gốc khoảng 11 km |
| MODIS LST | Nhiệt độ bề mặt ngày và đêm, lọc cờ chất lượng |
| NASADEM | Độ cao và dốc tham chiếu |
| JRC Global Surface Water | Tần suất nước lịch sử và số tháng có nước trong năm tham chiếu 2021 |

GEE trả thống kê min, max, trung bình, số pixel và tỷ lệ diện tích có dữ liệu cho mỗi ô. NASADEM và JRC là tham chiếu tĩnh. [API tổng hợp theo vùng](https://developers.google.com/earth-engine/apidocs/ee-image-reduceregions) · [ERA5-Land Hourly](https://developers.google.com/earth-engine/datasets/catalog/ECMWF_ERA5_LAND_HOURLY)
