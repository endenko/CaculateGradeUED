# Chạy thử backend AWS ở máy local

Lambda web nhận sự kiện **API Gateway HTTP API, payload format 2.0** qua `lambda_api.web.handler`. Trình duyệt dùng cùng một domain CloudFront. Origin mặc định là S3 frontend với `index.html` làm default root object. Các đường dẫn `/api/*`, `/cal/*` và `/health` dùng origin API Gateway, tắt cache, cho phép các method của Flask và chuyển tiếp query string cùng cookie OAuth bằng origin request policy AllViewerExceptHostHeader. Khi phát hành frontend, làm mới cache của HTML, /sw.js và các asset có URL cố định. Đặt `PUBLIC_BASE_URL` bằng URL CloudFront để tạo link lịch và OAuth callback.

Lambda OCR dùng `lambda_api.worker_runtime.handler`. SQS kích hoạt worker với `ReportBatchItemFailures`. Khi triển khai, cấu hình redrive và event source cho cả queue chính và DLQ, đặt `OCR_DLQ_ARN` để worker kết thúc các job đã hết lượt thử. Bucket ảnh cần cho phép presigned POST từ origin frontend qua CORS.

## Dữ liệu và frontend

1. Cài `python -m pip install -r requirements.txt`. Khai báo `MONGODB_URI` và `MONGODB_DB` trong môi trường hoặc file `.env` tại gốc repo. Dùng MongoDB replica set hoặc Atlas để hỗ trợ transaction khi seed.
2. Chạy `python seed_db.py`. Để nhập thêm link lịch và phiên đồng bộ Google từ bản sao SQLite, dùng `python seed_db.py --import-calendars path/to/grade.db`.
3. Chạy `python scripts/build_frontend.py`. Gói public nằm tại `dist/frontend/`. Trong AWS chỉ đưa nội dung thư mục này lên bucket frontend.
4. Để dùng giao diện Flask và OCR local với Mongo, chạy `python app.py` sau khi seed. Bật `OCR_BACKEND=sqs` cho luồng upload trực tiếp khi đã cấu hình bucket và queue.

## Đóng gói Lambda ZIP

Dùng Python 3.12 trên Amazon Linux 2023 x86_64 hoặc máy build Linux tương thích ABI. Từ gốc repo:

```sh
python lambda_api/build_web.py
python lambda_api/build_worker.py
```

Kết quả là `dist/lambda/web.zip` và `dist/lambda/worker.zip`. Chọn managed runtime Python 3.12, kiến trúc x86_64 và package type Zip cho cả hai function. Gói lớn hơn 50 MiB cần được đưa lên S3 cùng region để triển khai. Thư viện native và model trong worker được nén cùng mã nguồn, rồi giải nén vào `/tmp` khi môi trường Lambda khởi động lần đầu. Cấu hình bộ nhớ tạm worker 1.024 MiB ở đợt 5.

HTTP API cung cấp URL cho client gọi Lambda web. Kết nối từ web và worker đến MongoDB Atlas đi ra bằng mạng của Lambda. Địa chỉ nguồn có thể thay đổi. Ở đợt 5 cần đối chiếu đường kết nối đó với cấu hình network access của Atlas trước khi chạy thật. Thiết kế hiện tại dùng ZIP, AWS cấp phát public API endpoint và không khai báo NAT Gateway, Elastic IP hay repository ECR.

Luồng web dùng `POST /api/ocr/uploads`, POST ảnh và các trường ký sẵn lên S3, rồi `POST /api/ocr/jobs` với JSON chứa `id`. Poll `GET /api/ocr/jobs/<id>` để lấy kết quả. Hai endpoint đồng bộ cũ vẫn phục vụ bản Flask local. Trong chế độ SQS chúng trả HTTP 409 kèm đường dẫn mới; với ảnh điểm thành phần dùng mode `detail`.

## Staging

Template `deploy/aws/lambda/template.yaml` dùng trực tiếp hai ZIP trong `dist/lambda/`. Kiểm tra template bằng `sam validate --lint` với `--template-file deploy/aws/lambda/template.yaml`. Khi deploy, chọn stack `ued-grade-staging`, region `ap-southeast-1`, capability `CAPABILITY_IAM` và một bucket artifact SAM cùng region. Sau khi deploy, sync nội dung `dist/frontend/` lên output `FrontendBucket`. Truy cập qua output `Website`.

Parameter `MongoUri` là NoEcho, `MongoDatabase` mặc định là `ued_staging`. Khi chưa cấp URI, các API cần MongoDB trả HTTP 503. Dùng cùng database khi seed và khi cấu hình hai Lambda. Để nghiệm thu, kiểm tra `/api/stats`, tạo và thu hồi một lịch ICS thử, rồi upload một ảnh bảng điểm qua giao diện đến khi nhận kết quả. `/health` chỉ kiểm tra tiến trình web.

## GitHub Actions

Workflow `UED staging` chạy test, build frontend, đóng gói hai Lambda ZIP và kiểm tra SAM trên pull request vào `main`. Sau khi merge, workflow dùng lại các artifact do job kiểm tra của cùng lần chạy tạo ra, cập nhật stack hiện hữu, đồng bộ S3, làm mới CloudFront và kiểm tra trang chủ, health và workbook XLSX qua URL staging.

Stack riêng `ued-grade-staging-ci` cấp IAM role cho GitHub OIDC. Trust policy giới hạn ở nhánh `main` của repo này. Template nằm trong `deploy/aws/lambda/github-oidc.yaml`.

Khi có Atlas, thêm repository Actions secret `MONGODB_URI`, sau đó chọn **Actions → UED staging → Run workflow → main**. Lần deploy đó truyền URI vào parameter `MongoUri` cho cả hai Lambda. Workflow gọi trực tiếp Lambda web để kiểm tra kết nối từ AWS và nạp danh mục nếu database chưa có môn. Sau đó workflow kiểm tra số môn qua `/api/stats` trên CloudFront.
