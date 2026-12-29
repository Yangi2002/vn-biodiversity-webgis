# GEE: thu thập bằng chứng môi trường cho STAC_BOT

## Thu NDVI và độ ẩm không khí quanh điểm Bá bệnh

Từ thư mục LLM-Training, dùng script `..\vn-biodiversity-webgis-DB\scripts\gee\collect_ba_benh.py`.
Script đọc các điểm GBIF đã liên kết với hồ sơ Bá bệnh `PLANT-VN-00070` và chỉ chọn điểm
nằm trong ranh giới Việt Nam của kho GEE. Mỗi lượt chạy chọn một tháng đã kết thúc.

```powershell
$collector = '..\vn-biodiversity-webgis-DB\scripts\gee\collect_ba_benh.py'
$geeRun = '.\artifacts\gee\ba-benh-2024-11'
$apiEnv = '..\vn-biodiversity-webgis-API\.env'

.\.venv\Scripts\python.exe -X utf8 $collector collect --env-file $apiEnv --project 'vn-creature-biodiversity' --month 2024-11 --run $geeRun --resume --execute
.\.venv\Scripts\python.exe -X utf8 $collector check --run $geeRun
.\.venv\Scripts\python.exe -X utf8 $collector import --env-file $apiEnv --run $geeRun --execute
```

Lệnh `collect` dùng tài khoản Earth Engine đã xác thực. Lệnh `check` kiểm tra lô và tổng hợp
số lượng kết quả theo nguồn, gồm cả dữ liệu thiếu. Lệnh `import` kiểm tra lại tọa độ với
PostgreSQL và ghi bằng một giao dịch vào các bảng GEE sẵn có. Chạy lại với cùng thư mục sẽ
giữ các lô đã hoàn tất. Chọn thư mục mới nếu đổi tháng, project, mã hoặc tọa độ đầu vào.
Giữ thư mục kết quả trong ổ local vì kế hoạch chứa hình học điểm ghi nhận.

NDVI dùng median theo pixel của ảnh Sentinel-2 đã lọc theo lớp SCL trong tháng, sau đó tính
trung bình trong vùng đệm 500 m đã cắt biên giới. Độ ẩm tương đối của không khí ở 2 m tính
cho từng giờ từ nhiệt độ và điểm sương ERA5-Land, rồi lấy trung bình tháng ở ô lưới gốc
chứa điểm. Lưới khoảng 11 km. Thiếu ảnh hoặc giờ hợp lệ được lưu với giá trị null.

Để thử trong Assistant, hỏi “Trong tháng 11/2024, NDVI và độ ẩm tương đối của không khí
quanh các điểm ghi nhận cây Bá bệnh tại Việt Nam là bao nhiêu? Hiển thị bản đồ ghi nhận
và dẫn nguồn.” Có thể bấm một điểm rồi hỏi riêng cho cùng kỳ.

## Tài liệu quy trình thu thập tổng quát trước khi tái cấu trúc

Phần dưới ghi lại module cũ và định dạng đã dùng để tạo các lượt `occurrence-run`.

Module: `biodiversity_ai.geoai.gee`. CLI riêng: `biodiversity-gee`, hoặc
`python -m biodiversity_ai.geoai.gee`.

Module gọi Earth Engine Python API chính thức, không cào HTML. Phiên bản này
lấy **thống kê môi trường theo vùng và tháng**, xuất JSONL/CSV có nguồn gốc;
không tải toàn bộ ảnh vệ tinh hoặc xuất GeoTIFF. Không tự tạo bảng, ghi vào
PostgreSQL, đưa vào SFT/pretraining, chạy mô hình hoặc gọi từ Assistant.

## 1. Các nguồn và dữ liệu đầu ra

| Tên CLI | Asset ID | Kết quả | Scale |
| --- | --- | --- | --- |
| `sentinel2` | `COPERNICUS/S2_SR_HARMONIZED` | Median NDVI tháng, số ảnh hợp lệ/pixel | 10 m |
| `dynamic_world` | `GOOGLE/DYNAMICWORLD/V1` | Xác suất 9 lớp, tỷ lệ lớp trên pixel đủ tin cậy | 10 m |
| `chirps` | `UCSB-CHC/CHIRPS/V3/PENTAD` | Tổng lượng mưa từ 6 pentad/tháng, mm | 5.566 m |
| `era5_land` | `ECMWF/ERA5_LAND/MONTHLY_AGGR` | Nhiệt độ không khí, nhiệt độ/ẩm đất 0–7 cm, giáng thủy | 11.132 m |
| `nasadem` | `NASA/NASADEM_HGT/001` | Độ cao và độ dốc tham chiếu | 30 m |
| `jrc_water` | `JRC/GSW1_4/GlobalSurfaceWater` | Tần suất nước lịch sử và seasonality tham chiếu | 30 m |
| `modis_lst` | `MODIS/061/MOD11A2` | Nhiệt độ bề mặt ngày/đêm từ composite 8 ngày | 1.000 m |

`--sources core` chọn Sentinel-2 và Dynamic World. `--sources all` chọn cả bảy.
Cũng có thể truyền danh sách tên CLI, phân cách bằng dấu phẩy.

NASADEM và JRC chỉ thu một lần dưới dạng tham chiếu tĩnh, không lặp thành
quan sát của từng tháng. JRC v1.4 không cung cấp biến động sau năm 2021.
Số 5.566 và 11.132 trong bảng là số mét (dấu chấm phân cách hàng nghìn).

## 2. Chuẩn bị vùng nghiên cứu

Đầu vào là GeoJSON WGS84 `FeatureCollection`, có 1–50 feature. Mỗi feature
cần `properties.region_id` duy nhất (hoặc `id`) để liên kết với ô WebGIS,
khu bảo tồn hoặc mã occurrence. Không truyền mật khẩu hoặc API key vào properties.

- `Polygon` / `MultiPolygon`: dùng đúng hình học được cung cấp.
- `Point`: tạo vùng đệm theo `--point-buffer-m` (mặc định 500 m). Đây là vùng
  bối cảnh phân tích, không phải phạm vi phân bố thực của loài.
- Tọa độ theo thứ tự `[longitude, latitude]`, các vòng polygon phải đóng.
- Envelope 101–113°E, 7–24,5°N chỉ là lớp kiểm tra sơ bộ. Module **bắt buộc cắt
  mọi AOI theo ranh giới Việt Nam** đang dùng trong WebGIS:
  `vn-biodiversity-webgis-UI/public/geo/vietnam-provinces.geojson` (SimpleMaps).
  Vùng đệm Point được tạo trước rồi mới cắt. AOI không có phần diện tích giao
  với ranh giới làm dừng thu thập, không tự chuyển sang lấy dữ liệu ngoài VN.
- Plan chứa snapshot hình học, nguồn và SHA256 ranh giới. Không có tham số đổi
  quốc gia hoặc tắt clipping. Thiếu file ranh giới thì không lập được plan.
  Phạm vi theo đúng snapshot WebGIS, không phải ranh giới vùng biển/EEZ; độ chi
  tiết đường bờ, đảo và biên giới phụ thuộc bộ ranh giới này. Pixel khí hậu
  gốc có thể trải qua biên giới; chỉ vùng tổng hợp được giới hạn trong VN,
  không thể biến pixel 11 km thành phép đo riêng biệt ở từng phía biên giới.
- Chia AOI lớn thành các vùng nhỏ. Không giảm scale để né lỗi vì sẽ thay đổi
  ý nghĩa dữ liệu. Ngưỡng cố định: 5 triệu pixel mỗi vùng mỗi lần tổng hợp.

`configs/gee-regions.example.geojson` chỉ chứa điểm minh họa; không phải một
ghi nhận loài hay ranh giới khu bảo tồn đã xác minh. Thay bằng dữ liệu thật
trước khi thu thập cho nghiên cứu. File GeoJSON xuất từ dữ liệu thật nên nằm
trong thư mục dữ liệu local và giữ mã nguồn để liên kết.

Vùng quá nhỏ so với pixel khí hậu có thể không chứa tâm pixel nào; khi đó
thống kê có thể là null. Với khí hậu, dùng vùng nghiên cứu phù hợp hoặc vùng
đệm lớn hơn và ghi rõ support, không gọi dữ liệu 11 km là đo tại điểm 10 m.

## 3. Cài đặt và đăng nhập — chỉ người dùng chủ động chạy

Mở PowerShell:

```powershell
Set-Location 'D:\Duong\vn-biodiversity-webgis\vn-biodiversity-webgis-LLM-Training'
.\.venv\Scripts\python.exe -m pip install -e ".[gee]"
.\.venv\Scripts\earthengine.exe authenticate
```

Cần Google Cloud Project đã đăng ký Earth Engine, bật API và tài khoản có
quyền sử dụng. Module không gọi `ee.Authenticate()`, không mở trình duyệt,
không tự đọc file service-account key. Dùng credential Earth Engine đã xác
thực trên máy. Không commit credential vào repository.

Truyền project bằng `--project 'YOUR_GEE_PROJECT_ID'`, hoặc đặt biến
`GEE_PROJECT_ID` trong môi trường PowerShell. Module không tự nạp `.env`
backend và không cần API key của GBIF/iNaturalist.

### Xuất điểm nghiên cứu từ PostgreSQL — tùy chọn

Lệnh `export-regions` đọc bảng `gbif_occurrences`, tạo GeoJSON Point và manifest
để đưa sang lệnh `plan`. Chỉ đọc database; không gọi GEE hoặc sửa dữ liệu.
Yêu cầu `--execute` riêng; thiếu cờ này thì không đọc `.env` hoặc kết nối DB.

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee export-regions --env-file '..\vn-biodiversity-webgis-API\.env' --bbox 105.7 10.0 106.3 10.6 --start 2024-01-01 --end 2025-01-01 --limit 20 --output '.\datasets\gee\occurrence-regions-001.geojson' --execute
```

Bbox trên là ví dụ phạm vi để anh điều chỉnh, không phải lựa chọn khu nghiên
cứu đã chốt. Thứ tự: tây, nam, đông, bắc. Có thể dùng `--taxon-key` với GBIF
taxon key thật thay cho hoặc cùng bbox. Bắt buộc có ít nhất một bộ lọc;
không xuất toàn bộ dữ liệu quốc gia mặc định. Nếu chọn thời gian, truyền cả
start/end; end loại trừ. Đồng bộ khoảng thời gian này với câu hỏi nghiên cứu
và kỳ dữ liệu môi trường. Bản ghi ngày không phải ISO hợp lệ bị loại khi lọc.

Lệnh ưu tiên biến `BIODIVERSITY_DATABASE_URL`, sau đó `DATABASE_URL`. `.env`
chỉ bổ sung biến chưa có trong môi trường; không in chuỗi kết nối. Nếu máy đã
đặt biến cho database khác, kiểm tra môi trường trước khi gọi. Tham số schema
Prisma được xử lý bởi `PostgresSettings` hiện có của dự án.

Tối đa 50 điểm/run, kiểm tra tối đa 2000 candidate mặc định (có thể chỉnh
`--candidate-limit`, tối đa 5000). Chọn theo GBIF key tăng dần để chạy pilot,
không phải mẫu ngẫu nhiên hoặc đại diện sinh thái. SQL loại tọa độ thiếu và
cờ geospatial issue, lọc bbox/taxon/ngày, sau đó kiểm tra polygon Việt Nam tại
máy. Query có timeout 20 giây; transaction chỉ đọc. Không ghi thông tin người
quan sát, dữ liệu payload đầy đủ hoặc credential vào GeoJSON.

Nếu không có điểm phù hợp thì dừng, không tạo điểm giả hay file dữ liệu rỗng.
Manifest ghi hash ranh giới, nguồn, bộ lọc và số điểm. Các điểm xuất ra vẫn là
occurrence, không tự trở thành sampling-event. Lệnh không xuất polygon khu
bảo tồn từ điểm đại diện.

Sau đó lập plan từ file vừa xuất:

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee plan --regions '.\datasets\gee\occurrence-regions-001.geojson' --start 2024-01-01 --end 2025-01-01 --sources core --output '.\artifacts\gee\occurrence-core-plan-001.json'
```

## 4. Xem nguồn và lập kế hoạch — offline

Các lệnh này không cần cài Earth Engine hoặc đăng nhập; package cần được
cài editable như môi trường hiện có của dự án.

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee catalog

.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee plan --regions '.\configs\gee-regions.example.geojson' --start 2024-01-01 --end 2024-02-01 --sources core --output '.\artifacts\gee\core-plan.json'
```

`start` bao gồm ngày đầu, `end` loại trừ ngày cuối. Cả hai phải là ngày đầu
tháng để tránh cộng sai lượng mưa và trộn tháng không đầy đủ. Ví dụ trên
chỉ phân tích tháng 01/2024. Plan in vùng, nguồn, scale, phương pháp, danh sách
job và SHA256. Snapshot ranh giới nằm trong file plan, được lược khỏi phần
in ra terminal. Không ghi đè plan tồn tại; dùng tên mới khi thay đầu vào.

Ví dụ lên kế hoạch tất cả nguồn trong năm 2024: 5 nguồn thời gian × 12 tháng
+ 2 tham chiếu tĩnh = 62 job. Đổi `--regions` sang AOI thật của anh:

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee plan --regions '.\datasets\gee\study-regions.geojson' --start 2024-01-01 --end 2025-01-01 --sources all --output '.\artifacts\gee\all-2024-plan.json'
```

Nếu điểm được dùng để lấy bối cảnh khí hậu, cân nhắc một plan riêng với
`--sources chirps,era5_land --point-buffer-m 6000`. Một vùng đệm lớn hơn không
tăng độ phân giải nguồn. Tối đa 120 tháng và 50 vùng mỗi plan.

## 5. Thu thập thật — có gọi GEE

Chỉ chạy sau khi kiểm tra plan, thay project bằng project thực:

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee collect --plan '.\artifacts\gee\core-plan.json' --project 'YOUR_GEE_PROJECT_ID' --output '.\artifacts\gee\core-run-001' --execute
```

Hoặc dùng plan tất cả nguồn:

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee collect --plan '.\artifacts\gee\all-2024-plan.json' --project 'YOUR_GEE_PROJECT_ID' --output '.\artifacts\gee\all-2024-run-001' --execute
```

Mặc định giới hạn 200 job. Có thể điều chỉnh `--max-jobs`, tối đa 1000.
Mỗi job gửi yêu cầu tổng hợp đồng bộ, không tạo tác vụ batch/Drive hay upload
asset. Hạn mức/tài nguyên GEE vẫn áp dụng. Không có tự động giảm scale,
retry vô hạn hoặc thu thập toàn quốc mặc định.

## 6. Tiếp tục khi gián đoạn

```powershell
.\.venv\Scripts\python.exe -m biodiversity_ai.geoai.gee collect --plan '.\artifacts\gee\core-plan.json' --project 'YOUR_GEE_PROJECT_ID' --output '.\artifacts\gee\core-run-001' --execute --resume
```

Checkpoint JSON ghi riêng từng job, kiểm tra SHA256 và bỏ qua job đã hoàn
thành. Resume yêu cầu cùng plan và cùng mã module khi đã có kết quả. Ngoại lệ:
run failed/interrupted với 0 job, 0 record và chưa có checkpoint/output có thể
thử lại sau khi sửa code; manifest giữ hash code trước đó. Muốn đổi vùng/thời
gian hoặc code khi đã có dữ liệu thì tạo run mới. `no_images` cũng được lưu là kết quả;
muốn kiểm tra lại nguồn cập nhật cần run mới. Nếu process bị kill cứng,
kiểm tra không còn tiến trình chạy rồi mới xóa `.collect.lock` còn sót.

## 7. Kết quả và chất lượng

- `manifest.json`: trạng thái, nguồn, project ID, hash code/plan/output, số job
  và số record. Không lưu token hoặc nội dung lỗi từ credential.
- `plan.json`: snapshot vùng, tham số và danh sách job.
- `<source>-<month>.json`: checkpoint dữ liệu theo nguồn và kỳ.
- `environmental-evidence.jsonl`: một record mỗi vùng/nguồn/kỳ, có đơn vị,
  phương pháp, trạng thái, số ảnh, ID ảnh (tối đa 1000/job, có cờ cắt danh sách),
  thời điểm thu thập, thống kê mean/min/max/count và tỷ lệ pixel hợp lệ.
  Mỗi record ghi `country_code=VN`, hash ranh giới và diện tích vùng sau cắt
  khi có kết quả tổng hợp (trường hợp không có ảnh không có số liệu diện tích).
- `environmental-features.csv`: bảng số liệu cho chart hoặc các bước phân tích.

Trạng thái phân biệt `ok`, `no_images`, `no_valid_pixels`, `incomplete_month`,
`unexpected_monthly_count`, `partial_source_period`, `open_period` (tháng chưa
kết thúc tại thời điểm lấy dữ liệu). Null khác với số 0 thật.
`completed` là hoàn thành yêu cầu thu thập, không phải mọi vùng đều có dữ liệu.

S2 dùng SCL loại mây/bóng mây/pixel không hợp lệ, không chỉ lọc tỷ lệ mây toàn
scene. DW tính xác suất trung bình tháng, chọn lớp có xác suất lớn nhất và
chỉ tính tỷ lệ lớp trên pixel qua ngưỡng confidence. Các lớp DW giữ nguyên
nguồn (kể cả `crops`); đây là lớp phủ, không phải module nông nghiệp hay nhãn
hệ sinh thái đã kiểm chứng. `trees` không đồng nghĩa rừng tự nhiên.

CHIRPS yêu cầu 6 pentad ở mỗi pixel khi tổng hợp tháng; ảnh/pixel thiếu được
đánh dấu. ERA5 chuyển Kelvin sang Celsius và mét giáng thủy sang mm. MODIS
lọc QA, đổi raw×0,02−273,15, sau đó lấy trung bình các composite bắt đầu trong
tháng; không tuyên bố đây là trung bình tháng được gia quyền theo ngày.

JRC: pixel chưa từng phát hiện nước vẫn thiếu dữ liệu ở các band tương ứng;
mask phân số được chuyển sang nhị phân để tránh nhân trọng số occurrence
hai lần. Giá trị trung bình chỉ trên support hợp lệ, không phải tần suất nước
trung bình toàn AOI có điền 0. Phải xem cả coverage để diễn giải.

## 8. Gắn với roadmap STAC_BOT

Đầu ra là bằng chứng môi trường/feature, không phải văn bản pretraining hoặc
ground truth hệ sinh thái. `region_id` liên kết với occurrence/khu bảo tồn/ô
WebGIS; dữ liệu có thể phục vụ RAG hoặc chart sau một bước nhập có kiểm tra.
Module chưa tự nối vào assistant, embedding hay ghi vào cơ sở dữ liệu vận hành.
`export-regions --execute` là bước đọc database riêng, do người dùng chủ động gọi.

Các mô hình phân loại/dự báo cần được xây và đánh giá riêng. Bộ nguồn này
không cung cấp trực tiếp nhãn sinh cảnh xác minh, số cá thể, sampling effort,
pH đất hay dự báo khí hậu tương lai.

## 9. Kiểm thử offline

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_gee_ingestion.py tests/test_gee_regions.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src/biodiversity_ai/geoai tests/test_gee_ingestion.py tests/test_gee_regions.py
```

Kiểm thử dùng dữ liệu giả lập cho lỗi/khôi phục, không tạo dữ kiện sinh học
thật, không gọi GEE, database, inference hay training. Vì chưa chạy online,
cần một pilot AOI nhỏ để kiểm tra quyền truy cập, biểu thức server và chất
lượng kết quả trước khi mở rộng thu thập.

### Khi gặp EEException

CLI hiện in lỗi có cấu trúc và lưu diagnostic đã lọc bí mật trong manifest:
`phase` (khởi tạo hay xử lý job), `job_id`, `category`, `message`, `action`.
Không còn chỉ trả thông báo chung cho mọi EEException. Thông báo server được
lọc token, private key, email, credential trong URL và query URL trước khi xuất.

- `project_not_registered`: đăng ký project sử dụng Earth Engine trong Cloud Console.
- `api_disabled`: bật Earth Engine API ở đúng project.
- `authentication`: xác thực lại đúng tài khoản; có thể dùng
  `.\.venv\Scripts\earthengine.exe authenticate --force`.
- `permission_or_access`: kiểm tra quyền project hoặc quyền truy cập dataset theo message.
- `data_or_expression`: xem band/hình học và job được nêu để sửa pipeline.
- `request_size_or_timeout`: giảm kích thước AOI hoặc số vùng trong plan mới.

Phân loại lỗi chỉ là hỗ trợ; thông báo server cụ thể quyết định hướng xử lý.
Khi chưa biết nguyên nhân, gửi diagnostic mới để kiểm tra thay vì lặp cùng
lệnh nhiều lần. Module không tự xác thực, đổi IAM hay bật API.

Plan v1 trước thay đổi Vietnam-only không còn được chấp nhận. Tạo plan mới
và thư mục run mới bằng cùng các lệnh; không chỉnh hash để dùng lại plan cũ.

## 10. Tài liệu chính thức đã đối chiếu

- https://developers.google.com/earth-engine/guides/auth
- https://developers.google.com/earth-engine/apidocs/ee-image-reduceregions
- Các trang catalog nguồn được ghi trong `catalog.py` và từng record đầu ra.
