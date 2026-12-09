# nam
# Mini Search — công cụ tìm kiếm viết từ đầu bằng Python

Thu thập trang web → lưu SQLite → lập chỉ mục FTS5 → xếp hạng BM25 (FTS5 **và** Python thuần) → giao diện web Flask.
Tìm kiếm **không phân biệt dấu** (kể cả `đ → d`): gõ `dai hoc` vẫn ra "Đại học".

## Cài đặt (Python 3.9+)

```bash
pip install -r requirements.txt
```

## Chạy

```bash
# 1) Sửa USER_AGENT trong crawler.py: đổi your-email@example.com thành email thật của bạn
# 2) Nếu còn file search_engine.db cũ từ Phase 1: xóa nó (cùng file -wal / -shm)
python crawler.py            # ~200 trang (100 / domain), ~3–5 phút
python app.py                # mở http://127.0.0.1:5000
```

Tùy chọn crawler: `--max-pages 50 --delay-min 1 --delay-max 2 --seeds URL1 URL2 --per-domain 25`

## Tìm kiếm từ dòng lệnh

```bash
python search_core.py "dai hoc"                         # FTS5
python search_core.py "du lieu" --ranker python         # BM25 thuần Python
python search_core.py "giai*" --ranker both --preset fts5   # so sánh hai bộ xếp hạng
python search_core.py '"giai thuat" python' --any       # OR thay vì AND
```

Cú pháp truy vấn: `từ`, `"cụm từ chính xác"`, `tiền*`. Mặc định yêu cầu khớp **tất cả** các từ.

## Cấu trúc

| File | Vai trò |
|---|---|
| `schema.sql`, `database.py` | SQLite: bảng `pages` (văn bản gốc) + FTS5 (văn bản đã chuẩn hóa) + trigger tự đồng bộ + `fts5vocab` |
| `textnorm.py` | Chuẩn hóa dùng chung: NFC, `đ→d`, bỏ dấu, tách từ |
| `crawler.py` | Crawler BFS: robots.txt, User-Agent, timeout, giới hạn domain, trễ lịch sự, chuẩn hóa URL |
| `search_core.py` | Phân tích truy vấn, xếp hạng FTS5, snippet có `<mark>`, `compare()` |
| `mini_bm25.py` | BM25 thuần Python: preset `classic` (code gốc) và `fts5` (khớp chính xác FTS5) |
| `app.py`, `templates/` | Giao diện web + API `/api/search?q=...` |
| `test_phase3.py`, `test_app.py`, `python database.py --selftest` | Kiểm thử offline |

## Ghi chú thiết kế

- `pages.title/content` giữ nguyên bản gốc có dấu để hiển thị; `title_idx/content_idx` là bản đã `đ→d` để FTS5 lập chỉ mục. Các dấu khác do tokenizer `unicode61 remove_diacritics 2` xử lý.
- Dùng `INSERT ... ON CONFLICT DO UPDATE`, **không** dùng `INSERT OR REPLACE` (sẽ làm hỏng chỉ mục FTS5 external-content).
- FTS5 trả điểm âm (càng âm càng tốt); giao diện hiển thị `-bm25` nên điểm dương, càng cao càng tốt.
- Hai bộ xếp hạng dùng công thức khác nhau ở preset `classic` → hãy so **thứ hạng**, không so điểm thô. Preset `fts5` cho cùng điểm với SQLite (sai số ~1e-16).
- Với từ quá phổ biến (xuất hiện ở hơn nửa số trang), FTS5 cho điểm gần 0 — đó là hành vi bình thường.

## Kiểm thử

```bash
python database.py --selftest
python test_phase3.py
python test_app.py
```

