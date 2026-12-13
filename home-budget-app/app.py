import base64
import hashlib
import hmac
import json
import os
from functools import wraps
from pathlib import Path

from cryptography.fernet import Fernet
from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from budget_engine import BudgetEngine

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "home-budget-static-fallback-key")

DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
AUTH_FILE = DATA_DIR / ".auth"
EXPECTED_USERNAME = "BankAdmin"

engine = BudgetEngine(str(DATA_DIR))


# -----------------------------------------------------------------------------
# Template Filters
# -----------------------------------------------------------------------------

@app.template_filter("currency")
def currency_filter(value) -> str:
    try:
        num = float(value or 0.0)
    except (TypeError, ValueError):
        num = 0.0
    if num < 0:
        return f"-${abs(num):,.2f}"
    return f"${num:,.2f}"


# -----------------------------------------------------------------------------
# Encrypted .auth Credential Helpers
# -----------------------------------------------------------------------------

def _derive_fernet_key(password: str, salt: bytes) -> bytes:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 390_000, dklen=32)
    return base64.urlsafe_b64encode(dk)


def is_auth_initialized() -> bool:
    return AUTH_FILE.exists() and AUTH_FILE.stat().st_size > 0


def create_encrypted_auth_file(username: str, password: str) -> None:
    salt = os.urandom(16)
    key = _derive_fernet_key(password, salt)
    fernet = Fernet(key)

    payload = json.dumps({
        "username": username,
        "password_verifier": hashlib.sha256(password.encode("utf-8")).hexdigest(),
    }).encode("utf-8")

    encrypted_blob = fernet.encrypt(payload)
    record = json.dumps({
        "salt": base64.b64encode(salt).decode("ascii"),
        "ciphertext": encrypted_blob.decode("ascii"),
    })

    AUTH_FILE.write_text(record, encoding="utf-8")
    os.chmod(AUTH_FILE, 0o600)


def verify_encrypted_auth_file(username: str, password: str) -> bool:
    if not is_auth_initialized():
        return False
    try:
        record = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
        salt = base64.b64decode(record["salt"])
        ciphertext = record["ciphertext"].encode("ascii")

        key = _derive_fernet_key(password, salt)
        fernet = Fernet(key)
        decrypted = json.loads(fernet.decrypt(ciphertext).decode("utf-8"))

        expected_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
        return (
            hmac.compare_digest(decrypted.get("username", ""), username)
            and hmac.compare_digest(decrypted.get("password_verifier", ""), expected_hash)
        )
    except Exception:
        return False


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        if not is_auth_initialized() or session.get("authenticated_user") != EXPECTED_USERNAME:
            if is_ajax:
                return jsonify({
                    "ok": False,
                    "message": "Session expired. Redirecting to sign in...",
                    "redirect": url_for("auth"),
                }), 401
            return redirect(url_for("auth"))
        return view(*args, **kwargs)
    return wrapped


# -----------------------------------------------------------------------------
# Routes
# -----------------------------------------------------------------------------

@app.route("/auth", methods=["GET", "POST"])
def auth():
    first_connect = not is_auth_initialized()
    version = engine.get_version()

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if username != EXPECTED_USERNAME:
            flash("Invalid username. Username must be BankAdmin.", "error")
            return render_template("auth.html", first_connect=first_connect, version=version)

        if first_connect:
            if len(password) < 8:
                flash("Password must be at least 8 characters long.", "error")
                return render_template("auth.html", first_connect=True, version=version)
            if password != confirm_password:
                flash("Passwords do not match.", "error")
                return render_template("auth.html", first_connect=True, version=version)

            create_encrypted_auth_file(EXPECTED_USERNAME, password)
            session["authenticated_user"] = EXPECTED_USERNAME
            flash("BankAdmin password encrypted and saved to .auth.", "success")
            return redirect(url_for("dashboard"))
        else:
            if verify_encrypted_auth_file(username, password):
                session["authenticated_user"] = EXPECTED_USERNAME
                return redirect(url_for("dashboard"))
            flash("Authentication failed. Check your BankAdmin password.", "error")

    return render_template("auth.html", first_connect=first_connect, version=version)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth"))


@app.route("/", methods=["GET"])
@login_required
def dashboard():
    metrics = engine.get_dashboard_metrics()
    return render_template("dashboard.html", metrics=metrics)


@app.route("/manage", methods=["GET"])
@login_required
def manage():
    data = engine.get_management_data()
    return render_template("manage.html", data=data)


@app.route("/manage/update-rule", methods=["POST"])
@login_required
def manage_update_rule():
    rule_id = request.form.get("rule_id", "").strip()
    pattern = request.form.get("search_pattern", "").strip()
    norm_merchant = request.form.get("normalized_merchant", "").strip()
    selected_category = request.form.get("category_select", "").strip()
    custom_category = request.form.get("custom_category", "").strip()

    category = custom_category if selected_category == "__OTHER__" else selected_category
    if not rule_id or not pattern or not norm_merchant or not category:
        flash("Rule ID, SearchPattern, NormalizedMerchant, and Category are required.", "error")
        return redirect(url_for("manage"))

    ok, msg, _ = engine.update_rule(rule_id, pattern, norm_merchant, category)
    flash(msg, "success" if ok else "error")
    return redirect(url_for("manage"))


@app.route("/manage/delete-rule", methods=["POST"])
@login_required
def manage_delete_rule():
    rule_id = request.form.get("rule_id", "").strip()
    if not rule_id:
        flash("Rule ID is required.", "error")
        return redirect(url_for("manage"))

    ok, msg, _ = engine.delete_rule(rule_id)
    flash(msg, "success" if ok else "error")
    return redirect(url_for("manage"))


@app.route("/manage/recategorize-merchant", methods=["POST"])
@login_required
def manage_recategorize_merchant():
    norm_merchant = request.form.get("normalized_merchant", "").strip()
    selected_category = request.form.get("category_select", "").strip()
    custom_category = request.form.get("custom_category", "").strip()

    category = custom_category if selected_category == "__OTHER__" else selected_category
    if not norm_merchant or not category:
        flash("Merchant and Category are required.", "error")
        return redirect(url_for("manage"))

    ok, msg, _ = engine.recategorize_merchant(norm_merchant, category)
    flash(msg, "success" if ok else "error")
    return redirect(url_for("manage"))


@app.route("/manage/add-rule", methods=["POST"])
@login_required
def manage_add_rule():
    pattern = request.form.get("search_pattern", "").strip()
    norm_merchant = request.form.get("normalized_merchant", "").strip()
    selected_category = request.form.get("category_select", "").strip()
    custom_category = request.form.get("custom_category", "").strip()

    category = custom_category if selected_category == "__OTHER__" else selected_category
    if not pattern or not norm_merchant or not category:
        flash("SearchPattern, NormalizedMerchant, and Category are all required.", "error")
        return redirect(url_for("manage"))

    ok, msg, _ = engine.approve_exception_rule(pattern, norm_merchant, category)
    flash(msg, "success" if ok else "error")
    return redirect(url_for("manage"))


@app.route("/upload", methods=["POST"])
@login_required
def upload_statements():
    try:
        files = request.files.getlist("statements")
        account_type = request.form.get("account_type", "Auto-Detect")

        saved = 0
        for f in files:
            if f and f.filename and f.filename.lower().endswith(".csv"):
                safe_name = secure_filename(f.filename)
                f.save(engine.imports_dir / safe_name)
                saved += 1

        if saved == 0:
            flash("Please select at least one valid .csv bank statement.", "error")
            return redirect(url_for("dashboard"))

        result = engine.fnImportBankFolder(account_type=account_type)
        flash(
            f"[v{result['version']}] Processed {result['files_processed']} file(s), added {result['new_transactions']} new transactions "
            f"(Failed: {result['files_failed']}).",
            "success" if result["files_failed"] == 0 else "error",
        )
    except Exception as exc:
        app.logger.exception("Upload failed")
        flash(f"Upload error: {type(exc).__name__}: {exc}", "error")
    return redirect(url_for("dashboard"))


@app.route("/approve-rule", methods=["POST"])
@login_required
def approve_rule():
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    try:
        pattern = request.form.get("search_pattern", "").strip()
        norm_merchant = request.form.get("normalized_merchant", "").strip()
        selected_category = request.form.get("category_select", "").strip()
        custom_category = request.form.get("custom_category", "").strip()

        category = custom_category if selected_category == "__OTHER__" else selected_category

        if not pattern or not norm_merchant or not category:
            msg = "SearchPattern, NormalizedMerchant, and Category are all required."
            if is_ajax:
                return jsonify({"ok": False, "message": msg}), 400
            flash(msg, "error")
            return redirect(url_for("dashboard"))

        ok, msg, new_version = engine.approve_exception_rule(pattern, norm_merchant, category)
        if is_ajax:
            metrics = engine.get_dashboard_metrics()
            return jsonify({
                "ok": ok,
                "message": msg,
                "version": new_version,
                "category": category,
                "categories": metrics["categories"],
                "coverage": metrics["coverage"],
                "coverage_ok": metrics["coverage_ok"],
                "total_exceptions": metrics["total_exceptions"],
            }), (200 if ok else 400)

        flash(msg, "success" if ok else "error")
    except Exception as exc:
        app.logger.exception("Approve rule failed")
        err_msg = f"Error saving rule: {type(exc).__name__}: {exc}"
        if is_ajax:
            return jsonify({"ok": False, "message": err_msg}), 500
        flash(err_msg, "error")

    return redirect(url_for("dashboard"))


@app.route("/merchant-details", methods=["GET"])
@login_required
def merchant_details():
    raw_merchant = request.args.get("merchant", "").strip()
    if not raw_merchant:
        flash("No merchant specified.", "error")
        return redirect(url_for("dashboard"))

    try:
        details = engine.get_merchant_details(raw_merchant)
        return render_template("merchant_details.html", details=details)
    except Exception as exc:
        app.logger.exception("Merchant details failed")
        return f"<pre>Merchant details error: {type(exc).__name__}: {exc}</pre>", 500


@app.route("/refresh", methods=["POST"])
@login_required
def refresh_all():
    new_version = engine.refresh_all()
    flash(f"[v{new_version}] Refreshed all transactions and synced MerchantRules.", "success")
    return redirect(url_for("dashboard"))


@app.route("/download-ods", methods=["GET"])
@login_required
def download_ods():
    ods_path = engine.export_recalculated_ods()
    return send_file(
        ods_path,
        as_attachment=True,
        download_name=f"HomeBudget_v{engine.get_version()}.ods",
        mimetype="application/vnd.oasis.opendocument.spreadsheet",
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)