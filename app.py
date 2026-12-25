"""Flask routes for UED grade tools and the local or SQS-backed OCR workflow."""
import os
os.environ.setdefault("MALLOC_ARENA_MAX", "2")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("RAPID_LIMIT_SIDE", "960")

import re
from ocr.pipeline import (auto_correct_universal, parse_computer, extract_term,
                          reconstruct_lines, _fold_line, _run_ocr_file)

from flask import Flask, Response, render_template, request, jsonify, send_from_directory
from werkzeug.utils import secure_filename

import db
from academics import advising, regulations, roadmap, solver
from integrations import calendar_feed, export_xlsx, newsfeed
from integrations import cloud_jobs
if not cloud_jobs.enabled():
    from ocr import engines, ocr_queue
from flask_limiter import Limiter
from flask_limiter.errors import RateLimitExceeded
from flask_limiter.util import get_remote_address

app = Flask(__name__)
limiter = Limiter(key_func=get_remote_address, app=app, default_limits=[], storage_uri="memory://")
# One bucket for both OCR entry points so /api/process_ocr cannot dodge the cap.
ocr_limit = limiter.shared_limit("5 per minute; 30 per hour", scope="ocr")

# --- CẤU HÌNH (từ biến môi trường, không còn đường dẫn Windows cứng) ---
UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER', '/tmp/uploads' if (os.environ.get('VERCEL') or cloud_jobs.enabled()) else 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024 * 1024  # 32MB


@app.route('/')
def home():
    return render_template('index.html')


@app.route('/health')
def health():
    if cloud_jobs.enabled():
        return jsonify(success=True, status='ok', queue='sqs')
    try:
        ocr_queue.queue.ensure()
        worker_alive = ocr_queue.queue.worker_alive()
    except Exception:
        app.logger.exception("OCR queue health check failed")
        worker_alive = False
    if not worker_alive:
        app.logger.error("OCR queue consumer is not alive in pid %s", os.getpid())
    return jsonify({
        "success": True,
        "status": "ok",
        "ocr": engines.engine_status(),
        "queue_worker": worker_alive,
        "queue_pid": os.getpid(),
    })


@app.route('/api/stats')
def api_stats():
    return jsonify(db.stats())


@app.route('/api/programs')
def api_programs():
    return jsonify(roadmap.list_programs())


@app.route('/api/roadmap', methods=['POST'])
def api_roadmap():
    data = request.get_json(silent=True) or {}
    return jsonify(roadmap.build_roadmap(data.get('nganh') or '', data.get('courses') or []))


@app.route('/api/gpa_series', methods=['POST'])
def api_gpa_series():
    data = request.get_json(silent=True) or {}
    try:
        out = regulations.summarize({
            "courses": data.get("courses") or [],
            "program_credits": data.get("program_credits") or 130,
            "rule": data.get("rule") or "qd1586",
        })
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "semesters": out["semesters"], "cumulative": out["cumulative"]})


@app.route('/api/export.xlsx', methods=['POST'])
def api_export_xlsx():
    data = request.get_json(silent=True) or {}
    body = export_xlsx.build_xlsx(export_xlsx.grade_sheets(data))
    return Response(
        body,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': 'attachment; filename="bang-diem-ued.xlsx"'},
    )


@app.route('/sw.js')
def service_worker():
    resp = send_from_directory(app.static_folder, 'sw.js')
    resp.headers['Content-Type'] = 'application/javascript; charset=utf-8'
    resp.headers['Service-Worker-Allowed'] = '/'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.route('/manifest.webmanifest')
def web_manifest():
    resp = send_from_directory(app.static_folder, 'manifest.webmanifest')
    resp.headers['Content-Type'] = 'application/manifest+json; charset=utf-8'
    return resp


@app.route('/offline.html')
def offline_page():
    return send_from_directory(app.static_folder, 'offline.html')


@app.route('/api/lookup')
@limiter.limit("40 per minute", override_defaults=False)
def api_lookup():
    query = request.args.get('q', '')
    try:
        limit = int(request.args.get('limit') or 12)
    except ValueError:
        limit = 12
    payload = db.lookup_courses(query, limit=limit)
    response = jsonify(payload)
    response.headers['Cache-Control'] = 'public, max-age=120'
    return response


@app.route('/api/advise', methods=['POST'])
def api_advise():
    data = request.get_json(silent=True) or {}
    courses = data.get('courses') or []
    program = data.get('program_credits') or 130
    try:
        return jsonify({
            "success": True,
            "retake": advising.retake_suggestions(courses, target=data.get('target') or 'A', top_n=int(data.get('top_n') or 5)),
            "scholarship": advising.scholarship_report(courses, drl=data.get('drl'), discipline=bool(data.get('discipline')), program_credits=program),
            "warning": advising.warning_report(courses, program_credits=program, rule=data.get('rule') or 'qd1586'),
        })
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@app.route('/api/calendar/feed', methods=['POST'])
def calendar_feed_create():
    data = request.get_json(silent=True) or {}
    token = calendar_feed.save_feed(data.get("schedule") or {}, data.get("previous") or "")
    base = (os.environ.get("PUBLIC_BASE_URL") or request.host_url).rstrip("/")
    return jsonify({
        "success": True,
        "token": token,
        "https": f"{base}/cal/{token}.ics",
        "webcal": base.replace("https://", "webcal://").replace("http://", "webcal://") + f"/cal/{token}.ics",
    })


@app.route('/api/calendar/feed/revoke', methods=['POST'])
def calendar_feed_revoke():
    calendar_feed.revoke_feed((request.get_json(silent=True) or {}).get("token") or "")
    return jsonify({"success": True})


@app.route('/cal/<token>.ics')
def calendar_ics(token):
    schedule = calendar_feed.load_feed(token)
    if schedule is None:
        return Response("Không thấy lịch này.", status=404, mimetype="text/plain")
    return Response(calendar_feed.build_ics(schedule), mimetype="text/calendar; charset=utf-8")


@app.route('/api/calendar/google/status')
def google_calendar_status():
    return jsonify({"enabled": calendar_feed.oauth_enabled()})


@app.route('/api/calendar/google/start')
def google_calendar_start():
    if not calendar_feed.oauth_enabled():
        return jsonify({"success": False, "error": "Chưa cấu hình Google OAuth"}), 404
    import secrets
    state = secrets.token_urlsafe(16)
    sid = request.cookies.get("ued_gcal") or secrets.token_urlsafe(18)
    redirect_uri = (os.environ.get("PUBLIC_BASE_URL") or request.host_url).rstrip("/") + "/api/calendar/google/callback"
    response = app.redirect(calendar_feed.auth_url(redirect_uri, state))
    response.set_cookie("ued_gcal", sid, httponly=True, samesite="Lax", max_age=180 * 24 * 3600)
    response.set_cookie("ued_gcal_state", state, httponly=True, samesite="Lax", max_age=600)
    return response


@app.route('/api/calendar/google/callback')
def google_calendar_callback():
    if not calendar_feed.oauth_enabled():
        return jsonify({"success": False, "error": "Chưa cấu hình Google OAuth"}), 404
    if request.args.get("state") != request.cookies.get("ued_gcal_state"):
        return Response("Phiên OAuth không khớp.", status=400)
    import secrets
    redirect_uri = (os.environ.get("PUBLIC_BASE_URL") or request.host_url).rstrip("/") + "/api/calendar/google/callback"
    token = calendar_feed.exchange_code(request.args.get("code") or "", redirect_uri)
    sid = request.cookies.get("ued_gcal") or secrets.token_urlsafe(18)
    calendar_feed.save_google(sid, token.get("refresh_token") or "")
    response = app.redirect("/#lich")
    response.set_cookie("ued_gcal", sid, httponly=True, samesite="Lax", max_age=180 * 24 * 3600)
    return response


@app.route('/api/calendar/google/sync', methods=['POST'])
def google_calendar_sync():
    if not calendar_feed.oauth_enabled():
        return jsonify({"success": False, "error": "Chưa cấu hình Google OAuth"}), 404
    data = request.get_json(silent=True) or {}
    try:
        count = calendar_feed.sync_events(request.cookies.get("ued_gcal") or "", data.get("schedule") or {})
    except PermissionError as exc:
        return jsonify({"success": False, "error": str(exc), "auth": "/api/calendar/google/start"}), 401
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 502
    return jsonify({"success": True, "events": count})


@app.route('/api/faculties')
def api_faculties():
    return jsonify([f['khoa'] for f in db.stats()['faculties']])


@app.route('/api/match', methods=['GET'])
def api_match():
    """Debug/demo: fuzzy-match a free-text subject name."""
    q = request.args.get('q', '')
    mode = request.args.get('mode', 'handwriting')
    name, pct, tc = auto_correct_universal(q, mode)
    return jsonify({"query": q, "ten_mon": name, "percentage": pct, "tin_chi": tc})


@app.route('/api/search_subject', methods=['GET'])
def search_subject():
    query = request.args.get('q', '')
    if not query:
        return jsonify([])
    return jsonify(db.search_subjects(query, khoa=request.args.get('khoa') or None))


if not cloud_jobs.enabled():
    ocr_queue.queue.set_runner(_run_ocr_file)


@app.errorhandler(RateLimitExceeded)
def _rate_limited(_exc):
    if request.path.startswith('/api/lookup'):
        message = "Bạn tra cứu môn quá nhanh. Đợi một lát rồi gõ tiếp."
    else:
        message = "Bạn gửi ảnh OCR quá nhanh. Mỗi máy chỉ được 5 ảnh mỗi phút và 30 ảnh mỗi giờ. Đợi một lát rồi thử lại nhé."
    return jsonify({"success": False, "accepted": False, "error": message}), 429


def _save_upload():
    if 'file_anh' not in request.files:
        return None, (jsonify({"success": False, "error": "Chưa chọn file"}), 400)
    file = request.files['file_anh']
    if not file:
        return None, (jsonify({"success": False, "error": "File không hợp lệ"}), 400)
    filename = secure_filename(file.filename) or "scan.jpg"
    path = os.path.join(app.config['UPLOAD_FOLDER'], f"{os.urandom(4).hex()}_{filename}")
    file.save(path)
    return path, None


@app.route('/api/ocr/uploads', methods=['POST'])
@limiter.limit("5 per minute; 30 per hour")
def ocr_upload():
    if not cloud_jobs.enabled():
        return jsonify(local=True)
    return cloud_jobs.prepare(request.get_json(silent=True) or {})


@app.route('/api/ocr/jobs', methods=['POST'])
@ocr_limit
def ocr_job_submit():
    if cloud_jobs.enabled():
        return cloud_jobs.submit(request.get_json(silent=True) or {})
    path, err = _save_upload()
    if err:
        return err
    mode = request.form.get('mode', 'computer')
    ticket = ocr_queue.queue.submit(path, mode)
    if not ticket.get("accepted", True):
        try:
            os.remove(path)
        except OSError:
            pass
        return jsonify(ticket), 429
    return jsonify(ticket)


@app.route('/api/ocr/jobs/<job_id>')
def ocr_job_status(job_id):
    info = cloud_jobs.status(job_id) if cloud_jobs.enabled() else ocr_queue.queue.status(job_id)
    if not info.get("found"):
        return jsonify(info), 404
    return jsonify(info)


@app.route('/api/process_ocr', methods=['POST'])
@ocr_limit
def process_ocr():
    """Legacy synchronous route for local deployments."""
    if cloud_jobs.enabled():
        return jsonify(success=False, error="Use /api/ocr/uploads and /api/ocr/jobs", mode="computer"), 409
    path, err = _save_upload()
    if err:
        return err
    mode = request.form.get('mode', 'computer')
    ticket = ocr_queue.queue.submit(path, mode)
    if not ticket.get("accepted", True):
        try:
            os.remove(path)
        except OSError:
            pass
        return jsonify({"success": False, "error": ticket.get("error") or "Hàng đợi OCR đang đầy"}), 429
    info = ocr_queue.queue.wait(ticket["id"], timeout=110)
    if info.get("status") == "done":
        return jsonify(info.get("result") or {"success": False, "error": "OCR không trả kết quả"})
    if info.get("status") == "error":
        return jsonify(info.get("result") or {"success": False, "error": info.get("error") or "OCR lỗi"})
    return jsonify({"success": False, "error": "OCR quá thời gian chờ hàng đợi"}), 504


@app.route('/api/scan_detail_score', methods=['POST'])
def scan_detail_score():
    if cloud_jobs.enabled():
        return jsonify(success=False, error="Use /api/ocr/uploads and /api/ocr/jobs", mode="detail"), 409
    if 'file_anh' not in request.files:
        return jsonify({"success": False, "error": "Chưa chọn file"})
    file = request.files['file_anh']
    if file:
        filename = secure_filename(file.filename)
        path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(path)
        try:
            text = engines.tesseract_full_text(path)

            bp_match = re.search(r'bộ phận[^\d]*(\d+[\.,]\d+)', text, re.IGNORECASE)
            gk_match = re.search(r'giữa kỳ[^\d]*(\d+[\.,]\d+)', text, re.IGNORECASE)

            bp = float(bp_match.group(1).replace(',', '.')) if bp_match else None
            gk = float(gk_match.group(1).replace(',', '.')) if gk_match else None

            if bp is None and gk is None:
                return jsonify({"success": False, "error": "Không tìm thấy Điểm Bộ Phận hay Giữa Kỳ!"})

            return jsonify({"success": True, "bp": bp, "gk": gk})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)})
    return jsonify({"success": False, "error": "File không hợp lệ"})


@app.route('/api/academics', methods=['POST'])
def api_academics():
    try:
        return jsonify(regulations.summarize(request.get_json(force=True) or {}))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route('/api/semester_options', methods=['POST'])
def api_semester_options():
    data = request.get_json(force=True) or {}
    try:
        weights = tuple(data.get("weights") or (0.2, 0.3, 0.5))
        options = solver.semester_options(
            data.get("table2") or [],
            float(data.get("target") or 3.2),
            weights,
            limit=5,
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"options": options})


@app.route('/api/components', methods=['POST'])
def api_components():
    data = request.get_json(force=True) or {}
    try:
        return jsonify(regulations.component_result(data.get("parts") or []))
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.route('/api/drl', methods=['POST'])
def api_drl():
    data = request.get_json(force=True) or {}
    try:
        return jsonify(regulations.drl_result(data.get("scores") or {}, data.get("discipline") or "none"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route('/api/news')
def api_news():
    board = newsfeed.get_board()
    return jsonify({
        "posts": board.get("posts") or [],
        "calendar": board.get("calendar") or [],
        "source": board.get("source"),
        "facebook": board.get("facebook"),
        "cache": board.get("cache"),
        "stale": bool(board.get("stale")),
        "error": board.get("error"),
        "fetched_at": board.get("fetched_at_epoch"),
    })


if not db.MONGO_ENABLED:
    db.init_db()
    if not db.all_subjects():
        db.seed_from_csv()

if not cloud_jobs.enabled() and os.environ.get('WARMUP', '0') == '1':
    import threading
    threading.Thread(target=lambda: engines._get_rapid() if engines.OCR_HANDWRITING_ENGINE == 'rapid' else (engines._vietocr_is_available() and engines._get_hybrid()), daemon=True).start()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
