# Keylogger Giám Sát và Điều Khiển Từ Xa Qua Telegram (Rust)

Dự án là một công cụ giám sát và thu thập thông tin hoạt động máy tính chạy ngầm trên Windows (phục vụ mục đích nghiên cứu an ninh mạng, kiểm soát nội bộ hoặc sao lưu cá nhân). Toàn bộ tool được viết bằng **Rust** (`src/`), biên dịch thành một file `setup.exe` duy nhất, hỗ trợ lưu trữ cục bộ khi mất mạng và điều khiển từ xa thời gian thực qua Telegram Bot API.

---

## 🚀 Các Tính Năng Nổi Bật

1. **Giám Sát Phím & Clipboard An Toàn**:
   * Ghi nhận phím bấm thời gian thực, lọc sạch các ký tự điều khiển ASCII rác (ví dụ: `\x01` đại diện cho tổ hợp Ctrl+A).
   * Lắng nghe Clipboard (Bộ nhớ tạm sao chép). Tự động bỏ qua nếu độ dài văn bản sao chép vượt quá **500 ký tự** để bảo vệ hiệu năng và tránh phình dung lượng bộ đệm.

2. **Chụp Màn Hình & Webcam Định Kỳ**:
   * Tự động chụp ảnh màn hình định kỳ (mặc định 30 giây). Nếu màn hình **không thay đổi** so với ảnh vừa gửi thì bỏ qua (không mã hoá PNG, không ghi file, không upload) — chỉ gửi lại tối đa mỗi 5 phút như nhịp "heartbeat".
   * Đóng gói và gửi báo cáo phím kèm ảnh màn hình về Telegram theo chu kỳ (mặc định 120 giây).
   * Chụp ảnh webcam thời gian thực qua lệnh Telegram (sử dụng Windows API native, không cần cài đặt OpenCV hay thư viện ngoài).

3. **Thu Thập Dữ Liệu Trình Duyệt**:
   * Tích hợp sẵn công cụ **HackBrowserData**, được nén xz thành `hbd_payload.xz` rồi nhúng thẳng vào `setup.exe` lúc biên dịch (`build.rs` + `include_bytes!`) — trên máy mục tiêu không có file `.exe` nào nằm cạnh tool.
   * Lệnh `/browser` giải nén payload đã nhúng ra một thư mục tạm (`%TEMP%\klg_hbd_*`), chạy `hack-browser-data.exe dump -b all -c all -f json --zip` để trích xuất **cookie, password, history, bookmark, autofill, thẻ, lượt tải** của toàn bộ trình duyệt và profile trên máy mục tiêu, nén thành `results.zip` và gửi về Telegram; xong việc thì xóa cả thư mục tạm lẫn file nén.

4. **Điều Khiển Đích Danh Trên Nhiều Thiết Bị (Multi-Client Targeting)**:
   * Nếu chạy tool trên nhiều máy tính khác nhau dưới cùng một Bot Token, bạn có thể gửi lệnh điều khiển đích danh một máy bằng cách thêm hậu tố `@Tên_Máy` (ví dụ: `/webcam @Laptop-A`).
   * Các tin nhắn phản hồi từ tool gửi về Telegram luôn được dán nhãn in đậm tên máy ở đầu tin nhắn (ví dụ: `[Laptop-A] 📷 Webcam Captured`) để dễ dàng quản lý.

5. **Bảng Điều Khiển Nút Bấm Inline (Interactive Panel)**:
   * Khi gửi lệnh `/status`, mỗi máy online sẽ trả về một **Thẻ trạng thái** kèm hệ thống nút bấm tương tác nhanh bên dưới. Bấm nút dưới thẻ của máy nào thì lệnh chỉ thực thi trên máy đó, không bị chồng chéo.
   * Menu lệnh nhanh ở góc trái thanh chat (khi gõ `/`) tự động cấu hình tối giản gồm `/list`, `/status` và `/help` để tránh vô tình gửi lệnh hàng loạt.
   * Hỗ trợ lệnh `/list` để hiển thị nhanh danh sách tất cả các thiết bị đang online dưới dạng các nút bấm chứa tên máy trực quan để chọn xem status nhanh chóng.

6. **Chạy Ẩn Khởi Động Cùng Windows (Startup) & Tự Dọn Dẹp**:
   * Tự động sao chép chính nó vào thư mục Startup dưới tên giả lập `MicrosoftEdgeUpdate.exe` để duy trì hoạt động ngầm mỗi khi khởi động máy.
   * Tích hợp cơ chế tự dọn dẹp (Self-deletion) để tự động xóa file chạy tải về gốc sau khi nhân bản thành công vào Startup.

7. **Lưu Trữ Tạm Thời & Gửi Bù Khi Mất Mạng (Outbox Queue)**:
   * Khi máy mục tiêu mất kết nối Internet, ảnh màn hình và log phím được mã hóa lưu trữ tạm thời tại thư mục Cache ẩn của hệ thống.
   * Khi có mạng trở lại, hệ thống tự động quét và gửi bù dữ liệu cũ (mặc định thử lại mỗi 60 giây).

8. **Cơ Chế Tự Hủy An Toàn (Self-Destruct)**:
   * Lệnh `/destruct` sẽ tạo một script batch độc lập chạy ngầm để giải phóng tiến trình, xóa file thực thi gốc, xóa file khởi động cùng Windows, xóa toàn bộ thư mục dữ liệu cache tạm thời và tự xóa chính nó để không để lại bất kỳ dấu vết nào.
   * Yêu cầu nhập đúng cú pháp `/destruct Y @Tên_Máy` để xác nhận thực hiện nhằm tránh vô tình bấm nhầm.

9. **Thực Thi Lệnh Shell Từ Xa**:
   * Hỗ trợ chạy lệnh PowerShell (`/ps <lệnh>` — chạy được cả lệnh CMD như `ipconfig`, `dir`) trực tiếp từ Telegram và trả về kết quả phản hồi tức thời. Cú pháp thiếu tham số sẽ trả về hướng dẫn sử dụng, lệnh không hợp lệ sẽ được báo lại thay vì im lặng.

10. **Cơ Chế Chống Trôi & Tự Phục Hồi (Hardening)**:
    * **Mutual Exclusion**: Dùng Windows Named Mutex để đảm bảo chỉ một tiến trình chạy tại một thời điểm, chống nhân bản trùng khi cả bản gốc và bản Startup cùng khởi động (tránh `WinError 32`).
    * **Thread Watchdog**: Ba luồng poll Telegram / chụp màn hình / ghi phím được giám sát và tự khởi động lại nếu bất ngờ crash hoặc thoát. Thời gian chờ tăng dần theo cấp số nhân (5s → 10s → 20s → 40s → tối đa 60s) để tránh spam log khi một luồng hỏng vĩnh viễn, và tự reset về 5s khi luồng chạy ổn định trên 60 giây.
    * **Giới hạn lưu trữ**: Định kỳ 5 phút dọn ảnh cũ, tỉa outbox/`LOG`/bộ đệm phím theo ngưỡng dung lượng (luôn giữ lại file `data_0` chứa log chưa gửi được).
    * **Chia nhỏ tin nhắn HTML an toàn**: Log dài được cắt thành nhiều phần dưới 4096 ký tự, tự đóng/mở lại thẻ `<pre>/<b>` ở ranh giới để Telegram không báo lỗi parse.
    * **Giảm dấu vết (Stealth)**: Bộ đệm phím gom trong RAM rồi ghi theo lô (4 KB hoặc 15 giây/lần, thay vì mở file mỗi phím bấm); thư mục lưu trữ và toàn bộ file bên trong được ẩn bằng `SetFileAttributesW(HIDDEN|SYSTEM)` (không spawn `cmd attrib`); HTTP client dùng User-Agent giống Microsoft Edge; long-poll `getUpdates` 25 giây.
   * **Tối ưu CPU/I-O**: Hook bàn phím không cấp phát bộ nhớ (heap) cho mỗi phím bấm — thông tin cửa sổ đang focus được chụp lại mỗi giây một lần và chia sẻ qua `Arc`, phần phân tích tiêu đề (`app.exe - Title`) chỉ làm một lần lúc chụp; kiểm tra clipboard dùng `GetClipboardSequenceNumber()` nên chỉ đọc clipboard thật khi nội dung thay đổi; ảnh màn hình trùng nhau được lọc bằng hash pixel trước khi mã hoá PNG.

---

## 📁 Cấu Trúc Thư Mục Hoạt Động

Dữ liệu của công cụ được ẩn và lưu trữ tại đường dẫn hệ thống (nằm lẫn trong hồ sơ Edge, mang thuộc tính Hidden + System):
`%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Sync Data` (giả lập dữ liệu hồ sơ Edge để tránh bị người dùng phát hiện).

* `Sync Data/` (Thư mục gốc, ẩn Hidden + System)
  * `Local State` (Trạng thái: offset tin nhắn Telegram, các mốc thời gian gửi và cấu hình khoảng thời gian gửi/chụp).
  * `LOG` (Nhật ký vận hành hệ thống).
  * `data_1` (Bộ đệm lưu tạm phím bấm trước khi gửi – ghi theo lô từ RAM).
  * `data_2` (File tạm dùng khi trích bộ đệm phím để gửi).
  * `Cache/` (Thư mục lưu trữ tạm thời ảnh màn hình/webcam).
  * `Session Storage/` (Hàng đợi file chờ gửi bù khi mất mạng, gồm cả `data_0` chứa log phím chưa gửi được).
  * `Code Cache/` (Thư mục tạm chứa `results.zip` do HackBrowserData tạo ra ở lệnh `/browser`, bị xóa ngay sau khi gửi; đầu ra nằm trong `js/`).

---

## 🛠️ Cài Đặt & Cấu Hình

### 1. Yêu cầu môi trường (chỉ khi build):
* Cài **Rust toolchain** (https://rustup.rs) — Windows MSVC. Không cần Python, không cần thư viện ngoài.
* Lệnh `/browser` dùng payload `hbd_payload.xz` đã nhúng sẵn trong `setup.exe`, máy mục tiêu không cần cài thêm trình duyệt hay thư viện điều khiển trình duyệt.

### 2. Cấu hình Telegram trong mã nguồn:
Sao chép file mẫu rồi điền thông tin của bạn (hằng số được biên dịch thẳng vào binary):
```cmd
copy src\config.example.rs src\config.rs
```
* `CHAT_ID`: ID tài khoản Telegram nhận thông báo.
* `BOT_TOKEN` / `SECRET_KEY` (khoá bí mật cho `/auth <secret_key>`): lưu **đảo ngược** trong
  `config.rs` (`BOT_TOKEN_REV` / `SECRET_KEY_REV`) và được giải mã lúc chạy qua `bot_token()` /
  `secret_key()`, để quét chuỗi (`strings`, `findstr`) trên `setup.exe` không thấy token dạng
  `1234567890:AA...`. Cách đảo ngược giá trị của bạn:
  ```powershell
  powershell -c "$s='<giá trị của bạn>'; -join ($s[($s.Length-1)..0])"
  ```

---

## 🤖 Danh Sách Lệnh Điều Khiển Qua Telegram

Bạn có thể gửi lệnh trực tiếp hoặc bấm qua Menu ở góc trái chat Telegram:

| Lệnh | Mô tả | Định dạng cụ thể |
| :--- | :--- | :--- |
| `/list` | Liệt kê nhanh danh sách các thiết bị đang online dưới dạng các nút bấm chứa tên máy trực quan. | `/list` |
| `/status` | Xem trạng thái hoạt động, thời gian chạy và hiển thị bảng nút bấm điều khiển của từng máy. | `/status` hoặc `/status @Tên_Máy` |
| `/webcam` | Yêu cầu máy mục tiêu chụp ảnh webcam và gửi về. | `/webcam` hoặc `/webcam @Tên_Máy` |
| `/screen` | Chụp màn hình ngay lập tức (không chờ chu kỳ tự động) và gửi về Telegram. | `/screen` hoặc `/screen @Tên_Máy` |
| `/browser` | Chạy HackBrowserData để trích xuất cookie, password, history, bookmark... của mọi trình duyệt rồi gửi file nén `results.zip` về Telegram. | `/browser` hoặc `/browser @Tên_Máy` |
| `/clear` | Dọn dẹp sạch sẽ các ảnh màn hình tạm thời, outbox lỗi và làm trống bộ đệm phím bấm. | `/clear` hoặc `/clear @Tên_Máy` |
| `/name` | Xem tên máy hiện tại hoặc đổi tên đại diện (Alias) cho máy. | `/name` hoặc `/name <tên_mới> @Tên_Cũ` |
| `/interval` | Xem hoặc thay đổi thời gian định kỳ chụp màn hình (`screenshot`), gửi logs (`keylog`), quét thử lại (`outbox`). | `/interval <loại> <giây> @Tên_Máy` |
| `/pause` | Tạm dừng các hoạt động giám sát ngầm (keylog, chụp màn hình, kiểm tra clipboard) nhưng vẫn giữ kết nối nhận lệnh Telegram. | `/pause` hoặc `/pause @Tên_Máy` |
| `/resume` | Tiếp tục (chạy lại) các hoạt động giám sát ngầm đã bị tạm dừng. | `/resume` hoặc `/resume @Tên_Máy` |
| `/auth` | Chuyển quyền điều khiển tool sang tài khoản Telegram mới nếu tài khoản cũ bị khóa (die). | `/auth <secret_key>` |
| `/update` | Cập nhật file `.exe` phiên bản mới từ Telegram hoặc tải về trực tiếp từ link trực tiếp ngoài. | Đính kèm file với caption: <code>/update @Tên_Máy</code> hoặc gửi lệnh: <code>/update &lt;direct_link&gt; @Tên_Máy</code> |
| `/ps <lệnh>` | Chạy lệnh PowerShell trên máy mục tiêu và gửi kết quả về Telegram (chạy được cả lệnh CMD quen thuộc như `ipconfig`, `dir`, `tasklist`...). | `/ps <lệnh>` hoặc `/ps <lệnh> @Tên_Máy` |
| `/destruct` | Kích hoạt tự hủy tool, xóa sạch file chạy, Registry Startup và thư mục Cache lưu trữ (Yêu cầu nhập chữ Y để xác nhận). | `/destruct Y @Tên_Máy` |
| `/debug` | Gửi 50 dòng cuối của `debug.log` để chẩn đoán sự cố. | `/debug @Tên_Máy` |
| `/help` | Hiển thị bảng hướng dẫn sử dụng chi tiết này. | `/help` hoặc `/help @Tên_Máy` |

> Link cập nhật trực tiếp cho `/update`: `https://raw.githubusercontent.com/nauquu/vqnklgr/main/setup.exe`

---

## 🦀 Kiến Trúc Mã Nguồn (Rust)

Toàn bộ tool nằm trong thư mục `src/` (16 module), biên dịch ra một file **`setup.exe` ~ 6 MB** duy nhất, không cần Python hay trình phụ trợ nào trên máy mục tiêu.

| Module | Vai trò |
| :--- | :--- |
| `main.rs` | khởi động, named mutex, nhân bản vào Startup, Thread Watchdog |
| `router.rs` | xử lý toàn bộ lệnh Telegram `/...` + bảng điều khiển inline |
| `keylog.rs` | hook bàn phím `WH_KEYBOARD_LL` + clipboard |
| `screenshot.rs`, `webcam.rs` | chụp màn hình + webcam (GDI/GDI+ native) |
| `outbox.rs`, `media.rs`, `telegram.rs` | hàng đợi gửi bù, gửi media, Telegram Bot API |
| `browser.rs` | chạy HackBrowserData từ payload nhúng sẵn |
| `update.rs` | tự cập nhật qua `/update` |
| `storage.rs`, `state.rs` | dọn dẹp lưu trữ, đọc/ghi `state.json` |
| `globals.rs`, `config.example.rs`, `utils.rs`, `dynlib.rs` | trạng thái dùng chung, cấu hình (copy thành `config.rs` local), tiện ích, nạp DLL động |

### Cách build:
```cmd
build_rust.bat
```
hoặc thủ công:
```bash
cargo build --release
copy /Y target\release\setup.exe .\setup.exe
```

* **Payload HackBrowserData**: nhúng trực tiếp payload đã nén xz (`hbd_payload.xz`, ~3.1 MB) vào trong binary thông qua `build.rs` (`include_bytes!`). Thứ tự tìm kiếm khi chạy `/browser`: payload nhúng sẵn → `HackBrowserData\hack-browser-data.exe` cạnh file chạy. Nếu thiếu `hbd_payload.xz`, `build.rs` sẽ tự nén `HackBrowserData\hack-browser-data.exe` bằng `lzma-rs`; thiếu cả hai thì build vẫn chạy và `/browser` chỉ cần file cục bộ.
* Dữ liệu được lưu ở `%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Sync Data` (file trạng thái `Local State`).
* `panic = "unwind"` được giữ lại trong profile `release` để **Thread Watchdog** (`catch_unwind` + backoff 5s → 10s → ... → 60s) hoạt động đúng.

---

## 📦 Hướng Dẫn Build & Đóng Gói `setup.exe`

Dự án đi kèm script build tự động **`build_rust.bat`** (dùng `cargo`).

### Cách Build Nhanh (Khuyên Dùng):
1. Mở PowerShell hoặc Command Prompt tại thư mục chứa dự án: `c:\Users\MTC PC\Downloads\vibe\klg`
2. Nhấp đúp chuột chạy trực tiếp file **`build_rust.bat`** (hoặc chạy qua cmd: `.\build_rust.bat`).
3. Script sẽ tự động:
   * Kiểm tra `cargo` (Rust toolchain) đã được cài hay chưa.
   * Kiểm tra payload `hbd_payload.xz`; nếu thiếu thì `build.rs` tự nén từ `HackBrowserData\hack-browser-data.exe`.
   * Biên dịch `cargo build --release` với profile tối ưu dung lượng (`opt-level = "z"`, `lto = true`, `strip = true`) và không có màn hình console.
   * Copy thành phẩm `target\release\setup.exe` ra thư mục gốc dưới tên **`setup.exe`**.

### Build Thủ Công:
```bash
cargo build --release
copy /Y target\release\setup.exe .\setup.exe
```

* File đầu ra là một `setup.exe` duy nhất (~6 MB, chạy ẩn ngầm không console). Bạn có thể đổi tên thành `MicrosoftEdgeUpdate.exe` hoặc bất kỳ tên nào khác và khởi chạy trên máy mục tiêu.
* **Ngụy trang icon & thông tin file**: `build.rs` biên dịch `app.rc` bằng `windres` (mingw) để nhúng icon Microsoft Edge (`icon.ico`, nhiều kích thước 16→256) và bảng `VERSIONINFO` (`CompanyName = Microsoft Corporation`, `FileDescription = Microsoft Edge Update`, `OriginalFilename = MicrosoftEdgeUpdate.exe`...) vào `setup.exe`. Nhờ vậy bản sao ở Startup (`MicrosoftEdgeUpdate.exe`) có icon và trang Properties giống Edge Update thật; nếu máy build không có `windres` thì build vẫn chạy nhưng giữ icon mặc định.
* **Lưu ý Quan Trọng**: Hãy thêm thư mục chứa file `.exe` hoặc bản sao tại Startup (`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\MicrosoftEdgeUpdate.exe`) vào danh sách loại trừ (Exclusion) của Windows Defender hoặc phần mềm Antivirus trên máy thử nghiệm để tránh bị chặn chạy ngầm.
