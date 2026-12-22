================================================================================
SOCRATICKID - A Pedagogically Safe Agentic Tutor with Dynamic Scaffolding
Capstone Project 1 - CMU-SE 450 - Nhóm C1SE.04
Trường Quốc tế - Đại học Duy Tân
================================================================================

Thành viên : Lưu Vũ Thiên (trưởng nhóm), Nguyễn Cao Thống, Lê Hữu Thông,
             Nguyễn Gia Bảo
Mentor     : ThS. Lê Duy Linh
Mã nguồn   : https://github.com/C1SE-04/Capstone  (nhánh develop)
Bản chạy   : https://socratickid.vercel.app


1. GIỚI THIỆU
--------------------------------------------------------------------------------
SocraticKid là gia sư Toán AI cho học sinh lớp 4-9. Hệ thống gợi mở từng bước
theo phương pháp Socratic, không đưa sẵn đáp án, và báo cáo Điểm Tự Lực của
con cho phụ huynh.

Thư mục chính:
  backend/     API FastAPI (Python): agent AI, xác thực, báo cáo, quản trị
  frontend/    Giao diện web Next.js (React, TypeScript)
  docs/        Tài liệu kỹ thuật

Công nghệ: Next.js 16, React 19, FastAPI, PostgreSQL, Redis, Google Gemini,
scikit-learn, SymPy.


2. YÊU CẦU CÀI ĐẶT TRƯỚC
--------------------------------------------------------------------------------
  - Windows 10/11
  - Python 3.11.x       https://www.python.org/downloads/
                        (khi cài, chọn "Add Python to PATH")
  - Node.js 22.x LTS    https://nodejs.org
  - PostgreSQL          tạo database miễn phí tại https://neon.tech, hoặc cài
                        PostgreSQL trên máy
  - Gemini API key      https://aistudio.google.com/app/apikey

Tùy chọn (thiếu thì ứng dụng vẫn chạy, chỉ tắt tính năng tương ứng):
  - Redis (Upstash)     giới hạn lượt hỏi, bộ đếm KPI
  - Cloudinary          gửi ảnh bài toán
  - Google OAuth        nút đăng nhập bằng Google
  - Brevo hoặc SMTP     gửi email OTP và email cảnh báo phụ huynh

Kiểm tra phiên bản:
    python --version
    node -v


3. CÀI ĐẶT VÀ CHẠY BACKEND
--------------------------------------------------------------------------------
Mở PowerShell tại thư mục gốc của dự án (thư mục chứa file readme.txt này).

Bước 1. Tạo môi trường ảo và cài thư viện:
    cd backend
    python -m venv venv
    .\venv\Scripts\python.exe -m pip install -r requirements.txt

Bước 2. Tạo file cấu hình:
    Copy-Item .env.example .env

Bước 3. Mở backend\.env và điền:

    Bắt buộc:
      DATABASE_URL     chuỗi kết nối PostgreSQL. Dùng PostgreSQL trên máy thì
                       bỏ phần "?sslmode=require", ví dụ:
                       postgresql://postgres:MAT_KHAU@localhost:5432/socratickid
      GEMINI_API_KEY   khóa Gemini
      SECRET_KEY       chuỗi ngẫu nhiên từ 32 ký tự, tạo bằng lệnh:
                       python -c "import secrets; print(secrets.token_hex(32))"

    Nên thêm (hai dòng này chưa có trong .env.example):
      ADMIN_EMAIL      email đăng nhập trang quản trị
      ADMIN_PASSWORD   mật khẩu quản trị. Hãy tự đặt, không dùng giá trị mặc
                       định trong mã nguồn.
      Lưu ý: mỗi lần khởi động, backend đặt lại tài khoản quản trị theo hai
      giá trị này.

    Tùy chọn:
      REDIS_URL
      CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET
      GOOGLE_CLIENT_ID (phải trùng với frontend)
      BREVO_API_KEY, BREVO_SENDER_EMAIL, BREVO_SENDER_NAME
      hoặc SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM_EMAIL
    Dịch vụ nào không dùng thì xóa dòng mẫu tương ứng trong file .env.

    Các biến GEMINI_*_MODEL giữ nguyên như file mẫu.

Bước 4. Chạy backend:
    .\venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000

    Lần chạy đầu, backend tự tạo các bảng trong database và tài khoản quản trị.

Bước 5. Kiểm tra:
    http://127.0.0.1:8000        trả về {"message": "Welcome to Socratic
                                 Chatbot API!"}
    http://127.0.0.1:8000/docs   danh sách API (Swagger)


4. CÀI ĐẶT VÀ CHẠY FRONTEND
--------------------------------------------------------------------------------
Giữ backend đang chạy. Mở một cửa sổ PowerShell khác tại thư mục gốc.

Bước 1. Cài thư viện:
    cd frontend
    npm ci

Bước 2. Tạo file cấu hình:
    Copy-Item .env.example .env.local

Bước 3. Mở frontend\.env.local và điền:

    Bắt buộc:
      NEXTAUTH_SECRET           chuỗi ngẫu nhiên từ 32 ký tự
      NEXTAUTH_URL              http://localhost:3000
      NEXT_PUBLIC_BACKEND_URL   http://127.0.0.1:8000
      BACKEND_URL               http://127.0.0.1:8000

    Tùy chọn (đăng nhập Google):
      GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET
      Trên Google Cloud Console, khai báo redirect URI:
      http://localhost:3000/api/auth/callback/google

Bước 4. Chạy frontend:
    npm run dev

Bước 5. Mở trình duyệt tại http://localhost:3000


5. SỬ DỤNG NHANH
--------------------------------------------------------------------------------
  /try               dùng thử, không cần tài khoản
  Đăng ký học sinh   dùng username, chọn lớp 4-9 rồi hỏi bài ở khung chat
  Đăng ký phụ huynh  liên kết với tài khoản của con để xem báo cáo
  /admin             trang quản trị, đăng nhập bằng ADMIN_EMAIL và
                     ADMIN_PASSWORD


6. TRIỂN KHAI
--------------------------------------------------------------------------------
Database: tạo project PostgreSQL trên Neon, lấy chuỗi kết nối.

Backend (Render, Web Service):
    Root Directory   backend
    Build Command    pip install -r requirements.txt
    Start Command    uvicorn main:app --host 0.0.0.0 --port $PORT
    Environment      các biến ở mục 3, thêm:
                     PYTHON_VERSION=3.11.9
                     ENVIRONMENT=production
                     FRONTEND_URL=<địa chỉ frontend>

Frontend (Vercel):
    Root Directory   frontend
    Framework        Next.js
    Environment      các biến ở mục 4, trong đó NEXTAUTH_URL là địa chỉ
                     frontend, NEXT_PUBLIC_BACKEND_URL và BACKEND_URL là địa
                     chỉ backend

Nếu frontend dùng tên miền khác socratickid.vercel.app, thêm tên miền đó vào
allow_origins trong backend/main.py.


7. LỖI THƯỜNG GẶP
--------------------------------------------------------------------------------
"python -m venv venv" báo lỗi ensurepip
    Bản cài Python trên máy bị thiếu file. Chạy lại bộ cài Python 3.11, chọn
    "Repair", rồi tạo lại môi trường ảo.

"Thiếu biến môi trường DATABASE_URL"
    Chưa tạo backend\.env hoặc chưa điền DATABASE_URL.

Lần chạy đầu báo 'relation "curriculum_topics" does not exist'
    Chỉ là cảnh báo, vì lúc đó các bảng chưa được tạo. Backend tạo bảng ngay
    sau đó.

"Redis không khả dụng"
    Chỉ là cảnh báo. Ứng dụng vẫn chạy nhưng không giới hạn lượt hỏi.

Chat không trả lời hoặc báo lỗi 429
    Kiểm tra GEMINI_API_KEY và hạn mức tại Google AI Studio.

Frontend không gọi được backend
    Kiểm tra backend đang chạy ở cổng 8000 và NEXT_PUBLIC_BACKEND_URL. Sửa
    .env.local xong phải chạy lại "npm run dev".

Cổng 8000 hoặc 3000 đang bị chiếm
    Tắt chương trình đang dùng cổng đó rồi chạy lại.


Liên hệ: socratickidsupport@gmail.com
================================================================================
