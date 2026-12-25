import os
import re
from rapidfuzz import fuzz, process
import db
from academics import regulations
from utils import no_accent_vietnamese, normalize

def _x_overlap(group_a, group_b):
    """True if two word-groups share any horizontal extent (same table columns)."""
    a1 = min(w['x'] for w in group_a)
    a2 = max(w['x'] for w in group_a)
    b1 = min(w['x'] for w in group_b)
    b2 = max(w['x'] for w in group_b)
    return not (a2 < b1 or b2 < a1)


def _x_separated(group, word, min_gap=150):
    """True if `word` sits clearly to the left/right of the group (different
    table columns) — used to merge same-row column splits without merging
    stacked rows (which share x positions)."""
    g_min = min(w['x'] for w in group)
    g_max = max(w['x'] for w in group)
    if word['x'] < g_min:
        return (g_min - word['x']) >= min_gap
    if word['x'] > g_max:
        return (word['x'] - g_max) >= min_gap
    return False


def reconstruct_lines_anchor(word_list):
    """Handwriting rows: anchor each row on its left-most text (subject name) and
    attach every other token (credits / grade columns) to the anchor with the
    nearest skew-corrected Y. Robust to tilted photos where the right columns
    drift up/down relative to the names."""
    if not word_list:
        return []
    xs = sorted(w['x'] for w in word_list)
    x_min, x_max = xs[0], xs[-1]
    split = x_min + 0.35 * (x_max - x_min)
    anchors = sorted([w for w in word_list if w['x'] <= split and re.search(r'[^\W\d_]{2,}', w['text'])],
                     key=lambda w: w['y'])
    if len(anchors) < 2:
        return None
    # estimate skew: median slope between each right token and its naive-nearest anchor
    import statistics
    slopes = []
    for w in word_list:
        if w['x'] > split:
            a = min(anchors, key=lambda a: abs(a['y'] - w['y']))
            if w['x'] - a['x'] > 50:
                slopes.append((w['y'] - a['y']) / (w['x'] - a['x']))
    slope = statistics.median(slopes) if slopes else 0.0
    if abs(slope) > 0.15:
        slope = 0.0
    rows = {id(a): [a] for a in anchors}
    for w in word_list:
        if any(w is a for a in anchors):
            continue
        a = min(anchors, key=lambda a: abs(w['y'] - (a['y'] + slope * (w['x'] - a['x']))))
        rows[id(a)].append(w)
    lines = []
    for a in anchors:
        row = sorted(rows[id(a)], key=lambda k: k['x'])
        lines.append(" ".join(item['text'] for item in row))
    return lines


def _phone_row_cut(gaps):
    """Ngưỡng tách dòng cho ảnh điện thoại: khe trong một dòng nhỏ, khe giữa hai dòng lớn."""
    import statistics
    positive = sorted(gap for gap in gaps if gap >= 0.6)
    if len(positive) < 4:
        return 14.0
    median = statistics.median(positive)
    intra = [gap for gap in positive if gap <= max(median, 3.0) * 1.8]
    typical = statistics.median(intra) if intra else median
    big = [gap for gap in positive if gap >= max(8.0, typical * 2.8)]
    if big:
        return max(typical * 2.2, min(big) * 0.72)
    return max(10.0, typical * 3.0)


def reconstruct_lines_phone(word_list):
    """Nhóm từ theo khoảng cách dọc. Không gộp cột lệch sang dòng kế bên như ảnh chụp màn hình."""
    if not word_list:
        return []
    words = sorted(word_list, key=lambda item: item['y'])
    gaps = [words[index + 1]['y'] - words[index]['y'] for index in range(len(words) - 1)]
    cut = _phone_row_cut(gaps)
    lines = []
    current = [words[0]]
    for word, gap in zip(words[1:], gaps):
        if gap > cut:
            current.sort(key=lambda item: item['x'])
            lines.append(" ".join(item['text'] for item in current))
            current = [word]
        else:
            current.append(word)
    if current:
        current.sort(key=lambda item: item['x'])
        lines.append(" ".join(item['text'] for item in current))
    return lines


def reconstruct_lines(word_list, mode):
    if mode == 'phone':
        return reconstruct_lines_phone(word_list)
    if mode == 'handwriting':
        anchored = reconstruct_lines_anchor(list(word_list))
        if anchored:
            return anchored
    """Group words into lines by Y. Handwriting OCR boxes within one row can be
    vertically offset (subject column vs grade column), so side-by-side groups
    (clearly separated X positions) within a moderate Y gap are merged back."""
    if not word_list:
        return []
    word_list.sort(key=lambda k: k['y'])
    y_tolerance = 15 if mode == 'computer' else 40
    merge_gap = y_tolerance * 3
    lines = []
    current_line = []
    current_y = -100
    last_y = -100
    for w in word_list:
        if abs(w['y'] - current_y) > y_tolerance:
            if (current_line and abs(w['y'] - last_y) <= merge_gap
                    and _x_separated(current_line, w)):
                # same visual row, side-by-side columns with vertical offset -> merge
                current_line.append(w)
                last_y = w['y']
                continue
            if current_line:
                current_line.sort(key=lambda k: k['x'])
                lines.append(" ".join([item['text'] for item in current_line]))
            current_line = [w]
            current_y = w['y']
            last_y = w['y']
        else:
            current_line.append(w)
            last_y = w['y']
    if current_line:
        current_line.sort(key=lambda k: k['x'])
        lines.append(" ".join([item['text'] for item in current_line]))
    return lines


# ========================================================
# 🛡️ TRUNG TÂM SỬA TÊN & LẤY TÍN CHỈ CỨU HỘ
# ========================================================
def quy_doi_chuan(diem_so):
    """Thang A/B/C/D/F của Thông tư 08/2021 Điều 9 và QĐ 1473 Điều 20. Không có A+/B+."""
    try:
        clean = re.sub(r"[^\d,\.]", "", str(diem_so))
        d = float(clean.replace(',', '.'))
        letter, _pts = regulations.letter_from_score10(d)
        return letter
    except Exception:
        return 'F'


_ABBR = {
    'vn': 'viet nam', 'hcm': 'ho chi minh', 'ml': 'mac lenin', 'cnxh': 'chu nghia xa hoi',
    'gd': 'giao duc', 'gdtc': 'giao duc the chat', 'gdqp': 'giao duc quoc phong', 'pp': 'phuong phap',
    'ppdh': 'phuong phap day hoc', 'nckh': 'nghien cuu khoa hoc', 'csdl': 'co so du lieu',
    'ctdl': 'cau truc du lieu', 'cntt': 'cong nghe thong tin', 'th': 'tieu hoc', 'mn': 'mam non',
    'tv': 'tieng viet', 'ta': 'tieng anh', 'dc': 'dai cuong', 'ktdg': 'kiem tra danh gia',
}


def expand_abbr(q):
    return ' '.join(_ABBR.get(t, t) for t in q.split())


def auto_correct_universal(raw_name, mode, code=None, credit=None):
    """Fuzzy-match an OCR'd subject name against the all-faculty UED database.

    1. 8-digit UED course code found in the line -> exact lookup (100%).
    2. Diacritic-insensitive normalisation (utils.normalize).
    3. rapidfuzz: combined score = max(token_set_ratio, WRatio, ratio) with a
       length-penalty so short noise does not match long names.
    Returns (ten_mon, "NN%", tin_chi).
    """
    try:
        if code:
            hit = db.by_code(code)
            if hit:
                return hit['ten_mon'], "100%", hit['tin_chi']
        q = expand_abbr(normalize(raw_name))
        q = re.sub(r'^\d+\s+', '', q)
        subjects = db.all_subjects()
        if not q or not subjects:
            return raw_name, "0%", 3
        choices = [s['norm'] for s in subjects]
        idxs = []
        for scorer in (fuzz.WRatio, fuzz.ratio, fuzz.token_sort_ratio):
            idxs += [i for _, _, i in process.extract(q, choices, scorer=scorer, limit=15)]
        best, best_score = None, -1.0
        for idx in dict.fromkeys(idxs):
            n = choices[idx]
            sc = 0.6 * fuzz.ratio(q, n) + 0.4 * max(fuzz.partial_ratio(q, n), fuzz.token_set_ratio(q, n))
            # exact numeric suffix matters ("Giải tích 1" vs "Giải tích 2")
            dq, dn = re.findall(r'\d+', q), re.findall(r'\d+', n)
            if dq and dn and dq[-1] != dn[-1]:
                sc -= 15
            elif dq and dn and dq[-1] == dn[-1] and set(q.split()) <= set(n.split()):
                # "giai tich 1" should beat "giai tich so" when the DB name contains those tokens.
                sc += 22
            elif bool(dq) != bool(dn):
                sc -= 6
            if credit is not None and subjects[idx]['tin_chi'] == credit:
                sc += 4  # OCR'd credit agrees with the DB -> tie-breaker
            if sc > best_score:
                best, best_score = subjects[idx], sc
        pct = f"{int(round(min(max(best_score, 0), 100)))}%"
        threshold = 75 if mode == 'computer' else 65
        if best_score >= threshold:
            return best['ten_mon'], pct, best['tin_chi']
        return raw_name, pct, best['tin_chi'] if best_score >= 45 else 3
    except Exception as e:
        print("Lỗi matching:", e)
        return raw_name, "0%", 3


# ========================================================
# 💻 PARSER MÁY TÍNH + DÒNG HỌC KỲ TRÊN PORTAL
# ========================================================
_SKIP_FOLDED = (
    "trung binh", "tich luy", "ren luyen", "tong so", "so tin chi",
    "diem hp", "ten hoc phan", "phuc khao", "chi tiet", "dvht",
)


def _fold_line(line):
    return no_accent_vietnamese(line).lower()


def extract_term(lines):
    """Đọc 'Học kỳ: 2 - Năm học: 2024 - 2025'. Thiếu kỳ hoặc thiếu năm thì không đoán."""
    folded = _fold_line("\n".join(lines or []))
    hk = re.search(r"h\w{0,3}c\s*k[yi]\w*\s*[:\-]?\s*(he|\d)", folded)
    nam = re.search(r"n\w{0,3}m\s*h\w{0,3}c\s*[:\-]?\s*(20\d{2})\s*-\s*(20\d{2})", folded)
    if not hk or not nam:
        return None
    ky = hk.group(1)
    if ky == "he":
        hoc_ky = "he"
    elif ky in ("1", "2"):
        hoc_ky = ky
    else:
        return None
    y1, y2 = int(nam.group(1)), int(nam.group(2))
    if y2 != y1 + 1:
        return None
    return {"hoc_ky": hoc_ky, "nam_hoc": f"{y1}-{y2}"}


def term_label(term):
    if not term:
        return "Không xác định được kỳ/năm"
    ky = {"1": "1", "2": "2", "he": "hè"}.get(term.get("hoc_ky"), term.get("hoc_ky"))
    return f"Học kỳ {ky} · {term.get('nam_hoc')}"


def _grades_from_tail(tail):
    """Điểm ở đuôi dòng portal: hệ 10 lần 1 [lần 2] rồi hệ 4 lần 1 [lần 2].

    Có lần 2 thì lấy lần 2 (học lại). Không có điểm thập phân và không có chữ
    thì là môn đang học, không gán F.
    """
    decimals = []
    for raw in re.findall(r"\d+[\.,]\d+", tail or ""):
        val = float(raw.replace(",", "."))
        if 0 <= val <= 10:
            decimals.append(val)
    letters = [(m.group(1) + (m.group(2) or "")).upper()
               for m in re.finditer(r"(?<![A-Z])([A-DF])(\+)?(?![A-Z])", tail or "", re.I)]
    lan = 1
    if len(decimals) >= 2:
        score, lan = decimals[1], 2
    elif len(decimals) == 1:
        score = decimals[0]
    else:
        score = None
    if len(letters) >= 2:
        letter, lan = letters[-1], 2
        if score is not None and quy_doi_chuan(score)[0] != letter[0]:
            letter = quy_doi_chuan(score)
    elif len(letters) == 1:
        letter = letters[0]
        if score is not None:
            derived = quy_doi_chuan(score)
            if derived[0] != letter[0] or len(derived) > len(letter):
                letter = derived
    elif score is not None:
        letter = quy_doi_chuan(score)
    else:
        letter = None
    return {
        "diem_10": score,
        "diem_he_4": letter,
        "lan": lan if letter or score is not None else 1,
        "in_progress": letter is None and score is None,
    }


def _skip_ocr_line(line):
    folded = _fold_line(line)
    if any(bit in folded for bit in _SKIP_FOLDED):
        return True
    if (re.search(r"h\w{0,3}c\s*k[yi]", folded) and re.search(r"20\d{2}\s*-\s*20\d{2}", folded)
            and not re.search(r"\b\d{8}\b", line)):
        return True
    return False


def _clean_raw_name(raw_name):
    raw_name = re.sub(r'^\d+\s+\d{5,10}\s+', '', raw_name)
    raw_name = re.sub(r'^\d{5,10}\s+', '', raw_name)
    raw_name = re.sub(r'^\d+\s+', '', raw_name).strip()
    return raw_name


def _row_from_parts(raw_name, tin_chi, grades, line):
    raw_name = _clean_raw_name(raw_name)
    folded = _fold_line(raw_name)
    if any(bit in folded for bit in ("trung binh", "tich luy", "ren luyen", "tong so")):
        return None
    if len(raw_name) < 2:
        return None
    code_m = re.search(r'\b(\d{8})\b', line)
    credit = int(tin_chi) if str(tin_chi).isdigit() else None
    ten_mon, pct, _db_credit = auto_correct_universal(
        raw_name, 'computer', code_m.group(1) if code_m else None, credit=credit)
    if len(ten_mon) < 2:
        return None
    return {
        "raw_name": raw_name,
        "ten_mon": ten_mon,
        "percentage": pct,
        "tin_chi": credit if credit else 3,
        "diem_he_4": grades["diem_he_4"],
        "diem_10": grades["diem_10"],
        "lan": grades["lan"],
        "in_progress": grades["in_progress"],
        "ma_hp": code_m.group(1) if code_m else None,
    }


def parse_computer(lines):
    results = []
    pat_A = re.compile(r"(.+?)\s+(\d{2}[-.\s]\d{4})\s*(\d)\b")
    pat_B = re.compile(r"(.+?)\s+(\d)\s+(\d+[\.,]\d+)")
    pat_score = re.compile(r"^(.+?)\s+([1-9])\s+(\d+[\.,]\d+)\s*([A-DF]\+?)?\s*$", re.I)
    pat_letter = re.compile(r"^(.+?)\s+([1-9])\s+([A-DF]\+?|F)\s*$", re.I)

    for line in lines:
        line = line.strip()
        if not line or _skip_ocr_line(line):
            continue
        match = pat_A.search(line)
        mode = "A"
        if not match:
            mode = "B"
            match = pat_B.search(line)
        if match:
            raw_name = match.group(1).strip()
            tin_chi = match.group(3) if mode == "A" else match.group(2)
            tail = line[match.end():]
            if mode == "B":
                tail = f"{match.group(3)} {tail}"
            row = _row_from_parts(raw_name, tin_chi, _grades_from_tail(tail), line)
            if row:
                results.append(row)
            continue
        # Dòng ngắn kiểu "Giải tích 1  3  A" hoặc "Toán  3  8.5  A" — chỉ khi không phải dòng portal.
        simple = pat_score.match(line) or pat_letter.match(line)
        if not simple or re.search(r"\b\d{8}\b", line) or re.search(r"\d{2}-\d{4}", line):
            continue
        if simple.re is pat_score:
            tail = simple.group(3) + " " + (simple.group(4) or "")
        else:
            tail = simple.group(3)
        row = _row_from_parts(simple.group(1), simple.group(2), _grades_from_tail(tail), line)
        if row:
            results.append(row)
    return results


# ========================================================
# ✍️ PARSER VIẾT TAY (CHỐNG LƯỜI V38)
# ========================================================
def _split_handwriting_line(line):
    """Token-based split: <name> [credit] <score10> [letter...].
    The score is the LAST decimal token (7.5 / 7,5); if the decimal point was
    lost by OCR ("95"), a 2-digit 11..99 token is read as 9.5. Names may end
    in digits ("Giải tích 1", "Tiếng Anh B1.1") so we anchor from the score."""
    toks = line.split()
    score_i = None
    for i in range(len(toks) - 1, 0, -1):
        if re.fullmatch(r"\d{1,2}[\.,]\d{1,2}", toks[i]) and float(toks[i].replace(',', '.')) <= 10:
            score_i = i
            break
    fixed = None
    if score_i is None:
        for i in range(len(toks) - 1, 0, -1):
            t = toks[i]
            if re.fullmatch(r"\d{2}", t) and 11 <= int(t) <= 99:
                score_i, fixed = i, f"{t[0]}.{t[1]}"
                break
            if re.fullmatch(r"\d{1,2}", t) and int(t) <= 10 and i >= 2:
                score_i = i
                break
    if score_i is None:
        return None
    credit = None
    name_end = score_i
    if score_i >= 2 and re.fullmatch(r"[1-9]", toks[score_i - 1]):
        credit = toks[score_i - 1]
        name_end = score_i - 1
    name = " ".join(toks[:name_end]).strip()
    if not re.search(r"[^\W\d_]{2,}", name):
        return None
    return name, credit, fixed or toks[score_i], " ".join(toks[score_i + 1:])


def parse_handwriting(lines):
    results = []

    pat_score = re.compile(r"^(.+?)\s+([1-9])\s+(\d+[\.,]\d+)\s*([A-DF]\+?)?\s*$", re.I)
    pat_letter = re.compile(r"^(.+?)\s+([1-9])\s+([A-DF]\+?|F)\s*$", re.I)

    for line in lines:
        line = line.strip()
        simple = pat_letter.match(line)
        if simple and not re.search(r"\d+[\.,]\d+", line):
            raw_name, tin_chi, letter = simple.group(1), simple.group(2), simple.group(3).upper()
            ten_mon, pct, db_credit = auto_correct_universal(raw_name, 'handwriting', credit=int(tin_chi))
            results.append({
                "raw_name": raw_name.strip(),
                "ten_mon": ten_mon,
                "percentage": pct,
                "tin_chi": int(tin_chi) if tin_chi else db_credit,
                "diem_he_4": letter,
                "diem_10": None,
                "lan": 1,
                "in_progress": False,
            })
            continue
        scored = pat_score.match(line)
        if scored:
            line = f"{scored.group(1)} {scored.group(3)} {scored.group(4) or ''}".strip()
            # giữ tín chỉ bằng cách nhét lại sau khi tách theo điểm
            credit_hint = scored.group(2)
        else:
            credit_hint = None
        parts = _split_handwriting_line(line)
        if parts:
            raw_name_ocr, tin_chi_ocr, diem_10_str, phan_duoi = parts

            diem_chu_ocr = None
            match_chu = re.search(r"([A-DF])\s*([\+\-tTyY\*%\d]?)", phan_duoi, re.IGNORECASE)
            if match_chu:
                chu_cai = match_chu.group(1).upper()
                dau_kem_theo = match_chu.group(2).upper()
                # 't/y/*' AND digits are almost always a misread '+' in handwriting (e.g. C4 = C+)
                if dau_kem_theo in ['T', 'Y', '*', '%'] or dau_kem_theo.isdigit():
                    dau_kem_theo = '+'
                diem_chu_ocr = chu_cai + dau_kem_theo

            ten_mon_chuan, similarity_pct, db_credit = auto_correct_universal(
                raw_name_ocr, 'handwriting', credit=int(tin_chi_ocr) if tin_chi_ocr else None)

            final_tin_chi = int(credit_hint) if credit_hint else (int(tin_chi_ocr) if tin_chi_ocr is not None else db_credit)

            try:
                diem_10 = float(diem_10_str.replace(',', '.'))
            except Exception:
                diem_10 = -1.0
            decimal_seen = bool(re.search(r'[\.,]', diem_10_str or '')) and diem_10_str in line
            if diem_chu_ocr and not decimal_seen:
                # decimal point was lost/reconstructed -> the written letter is more reliable
                final_diem_he_4 = diem_chu_ocr
            elif 0.0 <= diem_10 <= 10.0 and decimal_seen:
                # the 10-point score is the source of truth; handwritten letters
                # (B+ vs B4 vs B%) are the most error-prone part of OCR
                final_diem_he_4 = quy_doi_chuan(diem_10)
            elif diem_chu_ocr:
                final_diem_he_4 = diem_chu_ocr
            else:
                final_diem_he_4 = quy_doi_chuan(max(diem_10, 0.0))

            if len(ten_mon_chuan) < 2:
                continue

            results.append({
                "raw_name": raw_name_ocr,
                "ten_mon": ten_mon_chuan,
                "percentage": similarity_pct,
                "tin_chi": final_tin_chi,
                "diem_he_4": final_diem_he_4,
                "diem_10": diem_10 if 0 <= diem_10 <= 10 else None,
                "lan": 1,
                "in_progress": False,
            })
    return results


def _run_ocr_file(path, mode):
    from ocr import engines, schedule_ocr
    from ocr.prepare import PhotoPrepareError
    prepared = None
    try:
        if mode == "detail":
            text = " ".join(w["text"] for w in engines.computer_words(path))
            scores = {}
            for key, label in (("bp", "bộ phận"), ("gk", "giữa kỳ")):
                match = re.search(label + r"[^\d]*(\d+[.,]\d+)", text, re.I)
                scores[key] = float(match[1].replace(",", ".")) if match else None
            if any(v is not None for v in scores.values()):
                return {"success": True, **scores}
            return {"success": False, "error": "Không tìm thấy điểm thành phần"}
        if mode in ("exam", "timetable"):
            words = engines.computer_words(path)
            parsed = schedule_ocr.parse_exam(words) if mode == "exam" else schedule_ocr.parse_timetable(words)
            parsed["rows"] = schedule_ocr.attach_catalog(parsed.get("rows") or [])
            return {
                "success": True,
                "mode": mode,
                "rows": parsed["rows"],
                "meta": {k: v for k, v in parsed.items() if k != "rows"},
                "engine": "rapidocr-onnx",
                "data": [],
            }
        from ocr.prepare import looks_like_phone_capture, prepare_exif_image, prepare_phone_image
        use_phone = mode == 'phone' or (mode == 'computer' and looks_like_phone_capture(path))
        if use_phone:
            prepared = prepare_phone_image(path)
            ocr_path = prepared
        elif mode != 'handwriting':
            prepared = prepare_exif_image(path)
            ocr_path = prepared or path
        else:
            ocr_path = path
        if mode == 'handwriting' and not use_phone:
            word_list, engine = engines.handwriting_words(ocr_path)
            lines = reconstruct_lines(word_list, mode)
            extracted_data = parse_handwriting(lines)
        else:
            word_list = engines.computer_words(ocr_path)
            lines = reconstruct_lines(word_list, 'phone' if use_phone else 'computer')
            extracted_data = parse_computer(lines)
            engine = 'rapidocr-onnx' if engines.OCR_HANDWRITING_ENGINE == 'rapid' else ('tesseract' if engines._tesseract_is_available() else 'paddle-det+vietocr')
            if use_phone:
                engine = engine + '+phone'
        term = extract_term(lines)
        for row in extracted_data:
            row["hoc_ky"] = term["hoc_ky"] if term else None
            row["nam_hoc"] = term["nam_hoc"] if term else None
            row["term_unknown"] = term is None
        return {
            "success": True,
            "data": extracted_data,
            "engine": engine,
            "term": term,
            "term_label": term_label(term),
        }
    except PhotoPrepareError as exc:
        return {"success": False, "error": str(exc)}
    except Exception as exc:
        return {"success": False, "error": str(exc)}
    finally:
        for leftover in (path, prepared):
            if not leftover:
                continue
            try:
                os.remove(leftover)
            except OSError:
                pass
