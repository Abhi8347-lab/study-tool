import json
import os
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# For Railway (or any PaaS): set DATA_DIR_PATH to a persistent volume mount path
# (e.g. /data). This keeps the SQLite DB and uploaded PDFs across deploys.
IS_VERCEL = bool(os.environ.get("VERCEL"))
PERSIST_DIR = os.environ.get("DATA_DIR_PATH") or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")

if PERSIST_DIR:
    PERSIST_DIR = os.path.abspath(PERSIST_DIR)
    INSTANCE_DIR = os.path.join(PERSIST_DIR, "instance")
    RESOURCE_DIR = os.path.join(PERSIST_DIR, "resources")
elif IS_VERCEL:
    # Vercel serverless demo: only /tmp is writable (ephemeral).
    # Data/uploads reset on cold starts or redeploys.
    INSTANCE_DIR = os.path.join("/tmp", "instance")
    RESOURCE_DIR = os.path.join("/tmp", "resources")
else:
    INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
    RESOURCE_DIR = os.path.join(BASE_DIR, "static", "resources")

DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(INSTANCE_DIR, exist_ok=True)
os.makedirs(RESOURCE_DIR, exist_ok=True)

db = SQLAlchemy()


def _normalize_db_url(url: str) -> str:
    # Railway/Heroku-style URLs may use postgres://; SQLAlchemy expects postgresql://
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")

    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        app.config["SQLALCHEMY_DATABASE_URI"] = _normalize_db_url(db_url)
    else:
        app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(
            INSTANCE_DIR, "study_planner.db"
        ).replace("\\", "/")

    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["UPLOAD_FOLDER"] = RESOURCE_DIR
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB

    db.init_app(app)

    with app.app_context():
        db.create_all()
        seed_database()
        ensure_admin()

    register_routes(app)
    return app


# -------------------- Models --------------------


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="student")  # student|admin

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Subject(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(200), nullable=False)
    type = db.Column(db.String(20), nullable=False)  # semester|external
    credits = db.Column(db.Integer, nullable=False, default=3)
    exam_date = db.Column(db.Date, nullable=True)
    exam_time = db.Column(db.String(50), nullable=True)
    venue = db.Column(db.String(100), nullable=True)
    # external-lab fields
    lab_manual_pdf = db.Column(db.String(300), nullable=True)
    record_work = db.Column(db.Text, nullable=True)
    observation_work = db.Column(db.Text, nullable=True)

    units = db.relationship("Unit", backref="subject", cascade="all, delete-orphan", order_by="Unit.number")
    experiments = db.relationship(
        "Experiment", backref="subject", cascade="all, delete-orphan", order_by="Experiment.number"
    )
    resources = db.relationship("Resource", backref="subject", cascade="all, delete-orphan")

    def to_dict(self):
        return {
            "id": self.id,
            "code": self.code,
            "name": self.name,
            "type": self.type,
            "credits": self.credits,
            "exam_date": self.exam_date.isoformat() if self.exam_date else None,
            "exam_time": self.exam_time,
            "venue": self.venue,
            "lab_manual_pdf": self.lab_manual_pdf,
            "record_work": self.record_work,
            "observation_work": self.observation_work,
        }


class Unit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey("subject.id"), nullable=False)
    number = db.Column(db.Integer, nullable=False)
    title = db.Column(db.String(200), nullable=False)
    notes_pdf = db.Column(db.String(300), nullable=True)


class Experiment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey("subject.id"), nullable=False)
    number = db.Column(db.Integer, nullable=False)
    title = db.Column(db.String(200), nullable=False)


class Resource(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey("subject.id"), nullable=False)
    kind = db.Column(db.String(30), nullable=False)  # practice|mid_paper
    title = db.Column(db.String(200), nullable=False)
    link = db.Column(db.String(300), nullable=False)


class UnitProgress(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    unit_id = db.Column(db.Integer, db.ForeignKey("unit.id"), nullable=False)
    completed = db.Column(db.Boolean, default=False)
    completed_at = db.Column(db.DateTime, nullable=True)
    __table_args__ = (db.UniqueConstraint("user_id", "unit_id", name="uq_user_unit"),)


class ExperimentProgress(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    experiment_id = db.Column(db.Integer, db.ForeignKey("experiment.id"), nullable=False)
    completed = db.Column(db.Boolean, default=False)
    completed_at = db.Column(db.DateTime, nullable=True)
    __table_args__ = (db.UniqueConstraint("user_id", "experiment_id", name="uq_user_experiment"),)


# -------------------- Helpers --------------------


def ensure_admin():
    admin = User.query.filter_by(username="admin").first()
    if not admin:
        admin = User(username="admin", role="admin")
        admin.set_password(os.environ.get("ADMIN_PASSWORD", "admin123"))
        db.session.add(admin)
        db.session.commit()


def seed_database():
    if Subject.query.first():
        return
    seed_path = os.path.join(DATA_DIR, "seed.json")
    if not os.path.exists(seed_path):
        return
    with open(seed_path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)

    for s in data.get("subjects", []):
        exam_date = None
        if s.get("exam_date"):
            exam_date = datetime.strptime(s["exam_date"], "%Y-%m-%d").date()
        subject = Subject(
            code=s["code"],
            name=s["name"],
            type=s["type"],
            credits=s.get("credits", 3),
            exam_date=exam_date,
            exam_time=s.get("exam_time"),
            venue=s.get("venue"),
            lab_manual_pdf=s.get("lab_manual_pdf"),
            record_work=s.get("record_work"),
            observation_work=s.get("observation_work"),
        )
        db.session.add(subject)
        db.session.flush()

        for u in s.get("units", []):
            db.session.add(
                Unit(
                    subject_id=subject.id,
                    number=u["number"],
                    title=u["title"],
                    notes_pdf=u.get("notes_pdf"),
                )
            )
        for e in s.get("experiments", []):
            db.session.add(
                Experiment(subject_id=subject.id, number=e["number"], title=e["title"])
            )
        for r in s.get("practice_questions", []):
            db.session.add(Resource(subject_id=subject.id, kind="practice", title=r["title"], link=r["link"]))
        for r in s.get("mid_papers", []):
            db.session.add(Resource(subject_id=subject.id, kind="mid_paper", title=r["title"], link=r["link"]))

    db.session.commit()


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return User.query.get(uid)


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_user():
            if request.is_json or request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required"}), 401
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.path))
        return f(*args, **kwargs)

    return wrapper


def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user or user.role != "admin":
            if request.is_json or request.path.startswith("/api/"):
                return jsonify({"error": "Admin access required"}), 403
            flash("Admin access required.", "error")
            return redirect(url_for("index"))
        return f(*args, **kwargs)

    return wrapper


def get_or_create_guest_user():
    """Fallback guest account (used only when no student name is set)."""
    user = User.query.filter_by(username="guest").first()
    if not user:
        user = User(username="guest", role="student")
        user.set_password("guest-local-account")
        db.session.add(user)
        db.session.commit()
    return user


def get_or_create_student_user(display_name):
    display_name = (display_name or "").strip()
    if not display_name:
        return None
    # Stable key per name (keeps a personal progress record in this browser/session context)
    key = "student_" + "".join(ch.lower() if ch.isalnum() else "_" for ch in display_name).strip("_")[:60]
    if not key or key == "student_":
        key = "student_user"
    user = User.query.filter_by(username=key).first()
    if not user:
        user = User(username=key, role="student")
        user.set_password("name-only-session-account")
        db.session.add(user)
        db.session.commit()
    return user


def active_user():
    user = current_user()
    if user:
        return user
    name = session.get("student_name")
    if name:
        user = get_or_create_student_user(name)
        if user:
            return user
    return get_or_create_guest_user()


def require_student_name():
    # Allow admin and already-identified students
    if session.get("user_id") or session.get("student_name"):
        return None
    next_url = request.path
    return redirect(url_for("enter_page", next=next_url))


def days_until(d):
    if not d:
        return None
    return (d - date.today()).days


def subject_progress(subject, user):
    if subject.type == "semester":
        total = len(subject.units)
        if total == 0:
            return {"completed": 0, "total": 0, "percent": 0}
        unit_ids = [u.id for u in subject.units]
        completed = UnitProgress.query.filter(
            UnitProgress.user_id == user.id,
            UnitProgress.unit_id.in_(unit_ids),
            UnitProgress.completed == True,  # noqa: E712
        ).count()
        return {"completed": completed, "total": total, "percent": round(completed * 100 / total)}
    else:
        total = len(subject.experiments)
        if total == 0:
            return {"completed": 0, "total": 0, "percent": 0}
        exp_ids = [e.id for e in subject.experiments]
        completed = ExperimentProgress.query.filter(
            ExperimentProgress.user_id == user.id,
            ExperimentProgress.experiment_id.in_(exp_ids),
            ExperimentProgress.completed == True,  # noqa: E712
        ).count()
        return {"completed": completed, "total": total, "percent": round(completed * 100 / total)}


def overall_progress(user):
    sem_subjects = Subject.query.filter_by(type="semester").all()
    ext_subjects = Subject.query.filter_by(type="external").all()
    total = 0
    completed = 0
    for s in sem_subjects:
        p = subject_progress(s, user)
        total += p["total"]
        completed += p["completed"]
    for s in ext_subjects:
        p = subject_progress(s, user)
        total += p["total"]
        completed += p["completed"]
    percent = round(completed * 100 / total) if total else 0
    return {"completed": completed, "total": total, "percent": percent}


def priority_score(subject, user):
    """Higher score = higher priority."""
    p = subject_progress(subject, user)
    remaining_ratio = 1 - (p["percent"] / 100.0)
    d = days_until(subject.exam_date)
    if d is None:
        urgency = 0.2
    elif d < 0:
        urgency = 0.1  # exam passed
    else:
        # closer exams get higher urgency; clamp to avoid division by zero
        urgency = 1.0 / (1 + max(d, 0))
    credit_weight = subject.credits / 4.0  # normalize around typical 4-credit max
    # Weighted combination: urgency and remaining work matter most
    score = (0.5 * urgency) + (0.3 * remaining_ratio) + (0.2 * credit_weight)
    return round(score, 4)


def build_study_plan(user, days=14):
    """Generate a day-by-day plan prioritizing subjects."""
    subjects = Subject.query.order_by(Subject.exam_date.asc()).all()
    # rank subjects
    ranked = []
    for s in subjects:
        p = subject_progress(s, user)
        d = days_until(s.exam_date)
        ranked.append(
            {
                "subject": s,
                "score": priority_score(s, user),
                "progress": p,
                "days_left": d,
            }
        )
    # Sort by score desc, then sooner exam
    ranked.sort(key=lambda x: (-x["score"], x["days_left"] if x["days_left"] is not None else 9999))

    # Build per-day tasks
    plan = []
    today = date.today()
    # collect pending items per subject in priority order
    pending_queue = []
    for item in ranked:
        s = item["subject"]
        if s.type == "semester":
            for u in s.units:
                prog = UnitProgress.query.filter_by(user_id=user.id, unit_id=u.id).first()
                if not (prog and prog.completed):
                    pending_queue.append(
                        {
                            "subject_code": s.code,
                            "subject_name": s.name,
                            "subject_type": s.type,
                            "kind": "unit",
                            "label": f"Unit {u.number}: {u.title}",
                            "exam_date": s.exam_date.isoformat() if s.exam_date else None,
                        }
                    )
        else:
            for e in s.experiments:
                prog = ExperimentProgress.query.filter_by(user_id=user.id, experiment_id=e.id).first()
                if not (prog and prog.completed):
                    pending_queue.append(
                        {
                            "subject_code": s.code,
                            "subject_name": s.name,
                            "subject_type": s.type,
                            "kind": "experiment",
                            "label": f"Exp {e.number}: {e.title}",
                            "exam_date": s.exam_date.isoformat() if s.exam_date else None,
                        }
                    )

    # distribute 2-3 tasks per day, round-robin-ish but respecting priority by front-loading
    tasks_per_day = 3
    idx = 0
    for i in range(days):
        day = today + timedelta(days=i)
        tasks = []
        for _ in range(tasks_per_day):
            if idx < len(pending_queue):
                tasks.append(pending_queue[idx])
                idx += 1
        plan.append(
            {
                "date": day.isoformat(),
                "label": day.strftime("%a, %d %b"),
                "is_today": day == today,
                "tasks": tasks,
            }
        )
        if idx >= len(pending_queue) and i >= 6:
            # don't produce empty far-future days beyond a week if nothing left
            # but we already appended this day; trim trailing empties later
            pass

    # Trim trailing empty days but keep at least 7 days
    last_non_empty = 6
    for i, d in enumerate(plan):
        if d["tasks"]:
            last_non_empty = i
    plan = plan[: max(7, last_non_empty + 1)]

    return {"ranked": ranked, "plan": plan}


# -------------------- Routes --------------------


def register_routes(app):
    @app.context_processor
    def inject_globals():
        return {
            "current_user": current_user(),
            "student_name": session.get("student_name"),
            "today": date.today(),
        }

    @app.template_filter("days_until")
    def days_until_filter(d):
        return days_until(d)

    @app.template_filter("datefmt")
    def datefmt(d, fmt="%d %b %Y"):
        if not d:
            return "TBA"
        if isinstance(d, str):
            return d
        return d.strftime(fmt)

    # ---------- Pages ----------

    @app.route("/", methods=["GET"])
    def enter_page():
        # Welcome / name-entry page (StudyFlow-style)
        if session.get("user_id") or session.get("student_name"):
            # Already identified; go to dashboard unless an explicit next is present
            next_url = request.args.get("next")
            if next_url and next_url.startswith("/"):
                return redirect(next_url)
            return redirect(url_for("dashboard"))
        return render_template("enter.html", next_url=request.args.get("next", ""))

    @app.route("/enter", methods=["POST"])
    def enter_submit():
        name = (request.form.get("display_name") or "").strip()
        next_url = (request.form.get("next_url") or "").strip()
        if len(name) < 2:
            flash("Please enter your name (at least 2 characters).", "error")
            return render_template("enter.html", next_url=next_url), 400
        session["student_name"] = name[:80]
        # Ensure a backing user record exists for progress tracking
        get_or_create_student_user(session["student_name"])
        if next_url and next_url.startswith("/"):
            return redirect(next_url)
        return redirect(url_for("dashboard"))

    @app.route("/switch-student")
    def switch_student():
        session.pop("student_name", None)
        flash("You can enter a different name now.", "success")
        return redirect(url_for("enter_page"))

    @app.route("/dashboard")
    def dashboard():
        gate = require_student_name()
        if gate:
            return gate
        user = active_user()
        sem_subjects = Subject.query.filter_by(type="semester").order_by(Subject.exam_date.asc()).all()
        ext_subjects = Subject.query.filter_by(type="external").order_by(Subject.exam_date.asc()).all()
        plan_data = build_study_plan(user, days=14)
        today_plan = next((d for d in plan_data["plan"] if d["is_today"]), {"tasks": []})
        overall = overall_progress(user)
        # attach progress for display
        for s in sem_subjects + ext_subjects:
            s.progress = subject_progress(s, user)
            s.days_left = days_until(s.exam_date)
        return render_template(
            "index.html",
            sem_subjects=sem_subjects,
            ext_subjects=ext_subjects,
            today_plan=today_plan,
            overall=overall,
        )

    @app.route("/index")
    def index():
        # Backward-compatible alias
        return redirect(url_for("dashboard"))

    @app.route("/planner")
    def planner_page():
        gate = require_student_name()
        if gate:
            return gate
        user = active_user()
        plan_data = build_study_plan(user, days=14)
        ranked = []
        for item in plan_data["ranked"]:
            s = item["subject"]
            ranked.append(
                {
                    "id": s.id,
                    "code": s.code,
                    "name": s.name,
                    "type": s.type,
                    "credits": s.credits,
                    "exam_date": s.exam_date.isoformat() if s.exam_date else None,
                    "days_left": item["days_left"],
                    "progress": item["progress"],
                    "score": item["score"],
                }
            )
        overall = overall_progress(user)
        return render_template("planner.html", ranked=ranked, plan=plan_data["plan"], overall=overall)

    @app.route("/subject/<code>")
    def subject_page(code):
        gate = require_student_name()
        if gate:
            return gate
        user = active_user()
        subject = Subject.query.filter_by(code=code).first_or_404()
        if subject.type == "external":
            return redirect(url_for("external_page", code=code))
        # units with progress
        units = []
        for u in subject.units:
            prog = UnitProgress.query.filter_by(user_id=user.id, unit_id=u.id).first()
            units.append(
                {
                    "id": u.id,
                    "number": u.number,
                    "title": u.title,
                    "notes_pdf": u.notes_pdf,
                    "completed": bool(prog and prog.completed),
                }
            )
        practice = Resource.query.filter_by(subject_id=subject.id, kind="practice").all()
        mid_papers = Resource.query.filter_by(subject_id=subject.id, kind="mid_paper").all()
        progress = subject_progress(subject, user)
        return render_template(
            "subject.html",
            subject=subject,
            units=units,
            practice=practice,
            mid_papers=mid_papers,
            progress=progress,
            days_left=days_until(subject.exam_date),
        )

    @app.route("/external/<code>")
    def external_page(code):
        gate = require_student_name()
        if gate:
            return gate
        user = active_user()
        subject = Subject.query.filter_by(code=code, type="external").first_or_404()
        experiments = []
        for e in subject.experiments:
            prog = ExperimentProgress.query.filter_by(user_id=user.id, experiment_id=e.id).first()
            experiments.append(
                {
                    "id": e.id,
                    "number": e.number,
                    "title": e.title,
                    "completed": bool(prog and prog.completed),
                }
            )
        practice = Resource.query.filter_by(subject_id=subject.id, kind="practice").all()
        mid_papers = Resource.query.filter_by(subject_id=subject.id, kind="mid_paper").all()
        progress = subject_progress(subject, user)
        return render_template(
            "external.html",
            subject=subject,
            experiments=experiments,
            practice=practice,
            mid_papers=mid_papers,
            progress=progress,
            days_left=days_until(subject.exam_date),
        )

    # ---------- Auth ----------

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            user = User.query.filter_by(username=username).first()
            if user and user.check_password(password):
                session["user_id"] = user.id
                session["username"] = user.username
                session["role"] = user.role
                flash("Logged in successfully.", "success")
                next_url = request.args.get("next") or url_for("index")
                return redirect(next_url)
            flash("Invalid username or password.", "error")
        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        flash("Logged out.", "success")
        return redirect(url_for("index"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            if not username or not password:
                flash("Username and password are required.", "error")
                return render_template("register.html")
            if len(password) < 4:
                flash("Password must be at least 4 characters.", "error")
                return render_template("register.html")
            if User.query.filter_by(username=username).first():
                flash("Username already taken.", "error")
                return render_template("register.html")
            user = User(username=username, role="student")
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            session["user_id"] = user.id
            session["username"] = user.username
            session["role"] = user.role
            flash("Account created.", "success")
            return redirect(url_for("index"))
        return render_template("register.html")

    # ---------- Admin ----------

    @app.route("/admin")
    @admin_required
    def admin_page():
        subjects = Subject.query.order_by(Subject.type.desc(), Subject.exam_date.asc()).all()
        return render_template("admin.html", subjects=subjects)

    @app.route("/admin/subject/add", methods=["POST"])
    @admin_required
    def admin_add_subject():
        code = (request.form.get("code") or "").strip().upper()
        name = (request.form.get("name") or "").strip()
        stype = (request.form.get("type") or "").strip().lower()
        credits_raw = (request.form.get("credits") or "3").strip()
        exam_date_raw = (request.form.get("exam_date") or "").strip()
        exam_time = (request.form.get("exam_time") or "").strip() or None
        venue = (request.form.get("venue") or "").strip() or None

        if not code or not name:
            flash("Subject code and name are required.", "error")
            return redirect(url_for("admin_page"))
        if stype not in ("semester", "external"):
            flash("Invalid subject type.", "error")
            return redirect(url_for("admin_page"))
        if Subject.query.filter_by(code=code).first():
            flash(f"Subject code '{code}' already exists.", "error")
            return redirect(url_for("admin_page"))
        try:
            credits = max(1, min(10, int(credits_raw)))
        except ValueError:
            credits = 3
        exam_date = None
        if exam_date_raw:
            try:
                exam_date = datetime.strptime(exam_date_raw, "%Y-%m-%d").date()
            except ValueError:
                flash("Invalid exam date.", "error")
                return redirect(url_for("admin_page"))

        subject = Subject(
            code=code,
            name=name,
            type=stype,
            credits=credits,
            exam_date=exam_date,
            exam_time=exam_time,
            venue=venue,
        )
        db.session.add(subject)
        db.session.flush()

        # Create sensible defaults so the subject page is usable immediately
        if stype == "semester":
            for i in range(1, 6):
                db.session.add(Unit(subject_id=subject.id, number=i, title=f"Unit {i}"))
        else:
            # default placeholders for external labs; admin can rename via DB/seed later
            default_exps = ["Experiment 1", "Experiment 2", "Experiment 3", "Experiment 4", "Experiment 5"]
            for i, title in enumerate(default_exps, start=1):
                db.session.add(Experiment(subject_id=subject.id, number=i, title=title))

        db.session.commit()
        flash(f"Added {code} ({stype}).", "success")
        return redirect(url_for("admin_page"))

    @app.route("/admin/subject/<int:subject_id>/delete", methods=["POST"])
    @admin_required
    def admin_delete_subject(subject_id):
        subject = Subject.query.get_or_404(subject_id)
        # Clean up progress rows tied to this subject's units/experiments
        unit_ids = [u.id for u in subject.units]
        exp_ids = [e.id for e in subject.experiments]
        if unit_ids:
            UnitProgress.query.filter(UnitProgress.unit_id.in_(unit_ids)).delete(synchronize_session=False)
        if exp_ids:
            ExperimentProgress.query.filter(ExperimentProgress.experiment_id.in_(exp_ids)).delete(synchronize_session=False)
        # Resources/units/experiments are cascaded via ORM relationship
        code = subject.code
        db.session.delete(subject)
        db.session.commit()
        flash(f"Deleted {code}.", "success")
        return redirect(url_for("admin_page"))

    @app.route("/admin/subject/<int:subject_id>/edit", methods=["POST"])
    @admin_required
    def admin_edit_subject(subject_id):
        subject = Subject.query.get_or_404(subject_id)
        subject.name = request.form.get("name", subject.name).strip()
        subject.credits = int(request.form.get("credits", subject.credits) or subject.credits)
        exam_date = request.form.get("exam_date", "").strip()
        subject.exam_date = datetime.strptime(exam_date, "%Y-%m-%d").date() if exam_date else None
        subject.exam_time = request.form.get("exam_time", subject.exam_time).strip() or None
        subject.venue = request.form.get("venue", subject.venue).strip() or None
        if subject.type == "external":
            subject.record_work = request.form.get("record_work", subject.record_work)
            subject.observation_work = request.form.get("observation_work", subject.observation_work)
        db.session.commit()
        flash(f"Updated {subject.code}.", "success")
        return redirect(url_for("admin_page"))

    @app.route("/admin/upload", methods=["POST"])
    @admin_required
    def admin_upload():
        subject_id = request.form.get("subject_id", type=int)
        kind = request.form.get("kind", "").strip()  # unit_notes|lab_manual|resource_practice|resource_mid
        file = request.files.get("pdf")
        if not file or not file.filename:
            flash("No file selected.", "error")
            return redirect(url_for("admin_page"))
        filename = secure_filename(file.filename)
        if not filename.lower().endswith(".pdf"):
            flash("Only PDF files are allowed.", "error")
            return redirect(url_for("admin_page"))
        # prefix to avoid collisions
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        stored_name = f"{stamp}_{filename}"
        save_path = os.path.join(app.config["UPLOAD_FOLDER"], stored_name)
        file.save(save_path)
        # Use /resources/ route so it works both locally and with a persistent volume
        rel_path = f"/resources/{stored_name}"

        subject = Subject.query.get_or_404(subject_id)
        if kind == "lab_manual":
            subject.lab_manual_pdf = rel_path
        elif kind == "unit_notes":
            unit_id = request.form.get("unit_id", type=int)
            unit = Unit.query.get_or_404(unit_id)
            if unit.subject_id != subject.id:
                abort(400)
            unit.notes_pdf = rel_path
        elif kind in ("resource_practice", "resource_mid"):
            title = request.form.get("title", "").strip() or filename.rsplit(".", 1)[0]
            rkind = "practice" if kind == "resource_practice" else "mid_paper"
            db.session.add(Resource(subject_id=subject.id, kind=rkind, title=title, link=rel_path))
        else:
            flash("Unknown upload kind.", "error")
            return redirect(url_for("admin_page"))

        db.session.commit()
        flash("PDF uploaded successfully.", "success")
        return redirect(url_for("admin_page"))

    # ---------- API ----------

    @app.route("/api/subjects")
    def api_subjects():
        user = active_user()
        subjects = Subject.query.order_by(Subject.exam_date.asc()).all()
        result = []
        for s in subjects:
            d = s.to_dict()
            d["days_left"] = days_until(s.exam_date)
            d["progress"] = subject_progress(s, user)
            result.append(d)
        return jsonify(result)

    @app.route("/api/plan")
    def api_plan():
        user = active_user()
        data = build_study_plan(user, days=14)
        ranked = []
        for item in data["ranked"]:
            s = item["subject"]
            ranked.append(
                {
                    "code": s.code,
                    "name": s.name,
                    "type": s.type,
                    "credits": s.credits,
                    "exam_date": s.exam_date.isoformat() if s.exam_date else None,
                    "days_left": item["days_left"],
                    "progress": item["progress"],
                    "score": item["score"],
                }
            )
        return jsonify({"ranked": ranked, "plan": data["plan"], "overall": overall_progress(user)})

    @app.route("/api/progress/unit/<int:unit_id>", methods=["POST"])
    def api_toggle_unit(unit_id):
        user = active_user()
        unit = Unit.query.get_or_404(unit_id)
        prog = UnitProgress.query.filter_by(user_id=user.id, unit_id=unit.id).first()
        if not prog:
            prog = UnitProgress(user_id=user.id, unit_id=unit.id, completed=False)
            db.session.add(prog)
        prog.completed = not prog.completed
        prog.completed_at = datetime.utcnow() if prog.completed else None
        db.session.commit()
        subject = Subject.query.get(unit.subject_id)
        return jsonify(
            {
                "unit_id": unit.id,
                "completed": prog.completed,
                "subject_progress": subject_progress(subject, user),
                "overall": overall_progress(user),
            }
        )

    @app.route("/api/progress/experiment/<int:experiment_id>", methods=["POST"])
    def api_toggle_experiment(experiment_id):
        user = active_user()
        exp = Experiment.query.get_or_404(experiment_id)
        prog = ExperimentProgress.query.filter_by(user_id=user.id, experiment_id=exp.id).first()
        if not prog:
            prog = ExperimentProgress(user_id=user.id, experiment_id=exp.id, completed=False)
            db.session.add(prog)
        prog.completed = not prog.completed
        prog.completed_at = datetime.utcnow() if prog.completed else None
        db.session.commit()
        subject = Subject.query.get(exp.subject_id)
        return jsonify(
            {
                "experiment_id": exp.id,
                "completed": prog.completed,
                "subject_progress": subject_progress(subject, user),
                "overall": overall_progress(user),
            }
        )

    @app.route("/api/progress/overall")
    def api_overall():
        user = active_user()
        # per subject summary
        subs = []
        for s in Subject.query.order_by(Subject.exam_date.asc()).all():
            subs.append(
                {
                    "code": s.code,
                    "name": s.name,
                    "type": s.type,
                    "progress": subject_progress(s, user),
                }
            )
        return jsonify({"overall": overall_progress(user), "subjects": subs})

    # Serve resources (also handled by static, but handy for explicitness)
    @app.route("/resources/<path:filename>")
    def resource_file(filename):
        upload_folder = app.config["UPLOAD_FOLDER"]
        # Check upload/persistent folder first, then fallback to repo static/resources
        if os.path.exists(os.path.join(upload_folder, filename)):
            return send_from_directory(upload_folder, filename)
        repo_static = os.path.join(BASE_DIR, "static", "resources")
        if os.path.exists(os.path.join(repo_static, filename)):
            return send_from_directory(repo_static, filename)
        abort(404)


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true", "yes")
    app.run(host="0.0.0.0", port=port, debug=debug)
