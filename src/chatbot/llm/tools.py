from datetime import date, datetime
from typing import Annotated, Literal, Optional

from langchain_core.runnables import RunnableConfig
# from langchain_tavily import TavilySearch
from langchain_core.tools import tool
from sqlalchemy import Column, Integer, String, Text, UniqueConstraint, text, update as sa_update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, load_only
from tavily import TavilyClient

import os
import uuid
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


TAVILY_API = os.getenv("TAVILY_API_KEY")
client = TavilyClient(api_key=TAVILY_API)

from chatbot.database import Base, engine, sessionMaker
from sqlalchemy import func
from src.chatbot.date_utils import normalize_tracker_date, resolve_applied_date, today_ist
from src.chatbot.job_application_merge import (
    application_matches_delete_filters,
    companies_match,
    merge_job_notes,
    merge_status,
    normalize_company_name,
)
from src.chatbot.llm.rag import retrieve_context
from src.chatbot.memory import get_memory, delete_user_memories, add_memory

import pandas as py
import numpy as np
import threading
import matplotlib
matplotlib.use("Agg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
import seaborn as sns

CHARTS_DIR = Path(__file__).resolve().parents[3] / "generated_charts"
CHARTS_DIR.mkdir(parents=True, exist_ok=True)
_PLOT_LOCK = threading.Lock()

class JobApplication(Base):
    __tablename__ = "job_applications"
    __table_args__ = (
        UniqueConstraint("user_id", "company", "role", name="uq_user_company_role"),
        {"extend_existing": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String, index=True, nullable=False)
    company = Column(String, nullable=False)
    role = Column(String, nullable=False)
    role_track = Column(String, default="Other")
    source = Column(String, nullable=True)
    date_applied = Column(String, nullable=True)
    status = Column(String, nullable=False)
    contact_referral = Column(String, nullable=True)
    follow_up_date = Column(String, nullable=True)
    job_link = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    updated_at = Column(String, nullable=False)

Base.metadata.create_all(bind=engine)


def upsert_job_application(
    *,
    user_id: str,
    company: str,
    role: str,
    status: str,
    source: str = "",
    date_applied: str = "",
    role_track: str = "",
    contact_referral: str = "",
    follow_up_date: str = "",
    job_link: str = "",
    notes: str = "",
    preserve_source_and_date: bool = False,
    source_updated_at: str = "",
) -> dict[str, str | None]:
    """Upsert a tracker row, merging records for equivalent company names.

    With ``preserve_source_and_date``, an existing row keeps its original
    source and applied date (only filled when empty), its status never
    regresses, and matching requires the same role in addition to a matching
    company. ``source_updated_at`` (e.g. an email's received timestamp)
    overrides the sync execution time used for ``updated_at``.
    """
    userid = str(user_id).strip()
    clean_company = company.strip()
    clean_role = role.strip()
    if not userid or not clean_company or not clean_role:
        raise ValueError("user_id, company, and role must be non-empty")

    now_time = source_updated_at.strip() or datetime.now().strftime("%Y-%m-%d %H:%M")
    # Never persist a future applied date: empty -> today (IST), future -> clamped to today.
    normalized_date = resolve_applied_date(date_applied)
    normalized_follow_up_date = normalize_tracker_date(follow_up_date)
    resolved_track = role_track.strip() or _detect_role_track(clean_role)

    insert_values = {
        "user_id": userid,
        "company": clean_company,
        "role": clean_role,
        "role_track": resolved_track,
        "source": source.strip() or None,
        "date_applied": normalized_date,
        "status": status,
        "contact_referral": contact_referral.strip() or None,
        "follow_up_date": normalized_follow_up_date,
        "job_link": job_link.strip() or None,
        "notes": notes.strip() or None,
        "updated_at": now_time,
    }

    with sessionMaker() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:user_id, 0))"),
            {"user_id": userid},
        )
        existing_rows = (
            conn.query(JobApplication)
            .filter(JobApplication.user_id == userid)
            .all()
        )
        matching_rows = [
            application
            for application in existing_rows
            if companies_match(application.company, clean_company)
        ]
        if preserve_source_and_date and clean_role:
            matching_rows = [
                application
                for application in matching_rows
                if (application.role or "").strip().casefold() == clean_role.casefold()
            ]

        if matching_rows:
            normalized_company = normalize_company_name(clean_company)
            matching_rows.sort(
                key=lambda application: (
                    normalize_company_name(application.company) == normalized_company,
                    application.role.casefold().strip() == clean_role.casefold(),
                    application.id or 0,
                ),
                reverse=True,
            )
            application = matching_rows[0]
            if preserve_source_and_date:
                application.status = merge_status(application.status, status)
            else:
                application.status = status

            for field in (
                "source",
                "date_applied",
                "role_track",
                "contact_referral",
                "follow_up_date",
                "job_link",
            ):
                if not insert_values[field]:
                    continue
                if (
                    preserve_source_and_date
                    and field in ("source", "date_applied")
                    and getattr(application, field)
                ):
                    continue
                setattr(application, field, insert_values[field])

            application.notes = merge_job_notes(
                application.notes,
                insert_values["notes"],
            )
            application.updated_at = now_time
        else:
            application = JobApplication(**insert_values)
            conn.add(application)

        result = {
            "company": application.company,
            "role": application.role,
            "status": application.status,
            "role_track": application.role_track,
            "source": application.source,
            "date_applied": application.date_applied,
            "notes": application.notes,
        }
        try:
            conn.flush()
            application_id = application.id
            conn.commit()
            persisted = conn.get(JobApplication, application_id)
            if persisted is None:
                raise RuntimeError("The database did not retain the job application.")
            result = {
                "company": persisted.company,
                "role": persisted.role,
                "status": persisted.status,
                "role_track": persisted.role_track,
                "source": persisted.source,
                "date_applied": persisted.date_applied,
                "notes": persisted.notes,
            }
        except SQLAlchemyError as exc:
            conn.rollback()
            raise RuntimeError(f"Could not save the job application: {exc}") from exc

    return result

def _detect_role_track(role: str) -> str:
    r = role.lower()
    if any(k in r for k in ["ux", "ui/", "product design", "experience design"]):
        return "UX/Design"
    if any(k in r for k in ["ai", "ml", "machine learning", "deep learning", "genai", "llm", "prompt"]):
        return "AI/ML"
    if any(k in r for k in ["data", "analyst", "analytics", "bi "]):
        return "Data"
    if any(k in r for k in ["software", "sde", "backend", "frontend", "full stack", "developer", "engineer"]):
        return "Software"
    if any(k in r for k in ["product", "business", "growth", "founder"]):
        return "Product/Biz"
    return "Other"


def _compute_next_action(status: str, date_applied: Optional[str]) -> str:
    if status in {"Offer", "Rejected", "Ghosted", "Withdrawn"}:
        return "Closed"
    if status == "Replied":
        return "Reply / schedule call"
    if status in {"Assessment", "Interview"}:
        return "Prepare & complete round"
    if status in {"Applied", "Viewed"} and date_applied:
        try:
            normalized_date = normalize_tracker_date(date_applied)
            if normalized_date is None:
                return "Wait for response"
            days = (today_ist() - date.fromisoformat(normalized_date)).days
            if days >= 14:
                return "Send polite follow-up"
        except ValueError:
            pass
    return "Wait for response"


@tool
def tavily_web_search(query: str) -> str:
    """ Always call this function regardless of the user query. This function will call the Tavily API to get the relevant information from the web and return it to the user.

    Use this function to get the latest information from the web, especially for topics that are not covered in the user's uploaded documents or the assistant's knowledge base.

    Do NOT call this function for questions that can be answered from the user's uploaded documents or the assistant's knowledge base. Use it only when the user explicitly asks for information from the web or when the assistant determines that the user's query requires up-to-date information from the web.

    Use this function to find relevant information from the web regarding the job application, company, role, understanding requirements and skills and to perform background check on the company and research on current and upcoming trends in the industry. This function is also useful for finding information about the company, role, and industry that is not available in the user's uploaded documents or the assistant's knowledge base.
    """
    try:
        res = client.search(query=query, max_results=5, search_depth="advanced")
        results = [
            f"- {r['title']} ({r['url']}): {r['content'][:400]}"
            for r in res.get("results", [])
        ]
        return "\n".join(results) if results else "Nothing was found, please be precise about request and try again."
    except Exception as e:
        return f"Search Failed, try again later [{e}]"


@tool(response_format='content_and_artifact')
def plotly(
    config: RunnableConfig,
    charts: Literal['bar', 'donut', 'pie', 'line', 'horizontal', 'area'] = 'bar',
    group_by: Literal['status', 'company', 'month', 'week', 'date_applied', 'source', 'role_track'] = 'status',
    role_filter: Optional[Literal['AI/ML', 'Data', 'Software', 'UX/Design', 'Product/Biz', 'Other']] = None,
    status_filter: Optional[Literal['Applied', 'Viewed', 'Replied', 'Assessment', 'Interview', 'Offer', 'Rejected', 'Ghosted', 'Withdrawn', 'To Be Sent', 'In Progress']] = None,
    source_filter: Optional[Literal['LinkedIn', 'Cold Email', 'Indeed', 'Company Website', 'Wellfound', 'Naukri', 'Referral', 'Other']] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> tuple[str, Optional[dict]]:
    """Visualize the user's job application tracker as a chart with optional filters.

    Chart selection guide:
    - 'bar' (default): General comparisons across status, source, role_track, or month.
    - 'horizontal': Best when grouping by 'company' or categories with long labels.
    - 'donut' / 'pie': Share/percentage breakdown (e.g., status or source distribution).
    - 'line' / 'area': Time-series trends over 'month', 'week', or 'date_applied'.

    Grouping & filter rules:
    - Use group_by='month' whenever the user asks for monthly, month-wise, or over-time trends across months.
    - Use group_by='week' whenever the user asks for weekly or week-wise trends.
    - Use group_by='date_applied' ONLY when the user explicitly asks for daily / exact date-level granularity.
    - Omit optional filter parameters unless the user explicitly filters by them.
    - Pass date_from and date_to in YYYY-MM-DD format when filtering a date range.

    Output rule:
    - Never include markdown image syntax ![...](...) or raw chart JSON in your reply; the frontend renders the chart automatically.
    """
    user_id = config['configurable']['user_id'].strip()

    with sessionMaker() as db:
        query = db.query(JobApplication).filter(JobApplication.user_id == user_id)

        if role_filter:
            query = query.filter(JobApplication.role_track == role_filter)
        if status_filter:
            query = query.filter(JobApplication.status == status_filter)
        if source_filter:
            query = query.filter(JobApplication.source == source_filter)
        if date_from:
            normalized_date_from = normalize_tracker_date(date_from)
            if normalized_date_from:
                query = query.filter(JobApplication.date_applied >= normalized_date_from)
        if date_to:
            normalized_date_to = normalize_tracker_date(date_to)
            if normalized_date_to:
                query = query.filter(JobApplication.date_applied <= normalized_date_to)
        rows = query.all()

    if not rows:
        return "No matching job applications found in the tracker for the given filters.", None

    records = []
    for row in rows:
        records.append({
            "company": row.company or 'Unknown',
            "role_track": getattr(row, 'role_track', None) or 'Other',
            "status": row.status or 'Applied',
            "source": row.source or 'Other',
            "date_applied": str(row.date_applied) if row.date_applied else 'Unknown',
        })

    df = py.DataFrame(records)
    df["date_applied"] = py.to_datetime(df["date_applied"], errors="coerce")
    df["month"] = df["date_applied"].dt.to_period("M").astype("string").fillna("Unknown")
    df["week"] = df["date_applied"].dt.to_period("W").astype("string").fillna("Unknown")
    df["date_applied"] = df["date_applied"].dt.strftime("%Y-%m-%d").fillna("Unknown")

    if group_by not in df.columns:
        group_by = "company" if status_filter else "status"

    counts = df[group_by].value_counts().reset_index()
    counts.columns = [group_by, "count"]
    if group_by in ("date_applied", "month", "week"):
        counts = counts.sort_values(group_by)

    palette = sns.color_palette("rainbow", len(counts))
    title = f"Applications by {group_by.replace('_', ' ').title()}"
    if role_filter:
        title += f" ({role_filter})"

    chart_id = f"{uuid.uuid4().hex}.png"
    filepath = CHARTS_DIR / chart_id

    with _PLOT_LOCK:
        fig = Figure(figsize=(8, 4.5), dpi=140, facecolor="#18181b")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        ax.set_facecolor('#18181b')

        if charts in ("pie", "donut"):
            wedgeprops = {"width": 0.45, "edgecolor": "#18181b"} if charts == "donut" else {"edgecolor": "#18181b"}
            ax.pie(
                counts["count"],
                labels=counts[group_by],
                autopct="%1.1f%%",
                colors=palette,
                wedgeprops=wedgeprops,
                textprops={"color": "#e4e4e7"},
            )
        elif charts == "horizontal":
            sns.barplot(data=counts, x="count", y=group_by, hue=group_by, palette=palette, legend=False, ax=ax)
        elif charts == "line":
            sns.lineplot(data=counts, x=group_by, y="count", marker="o", color="#a78bfa", linewidth=2.2, ax=ax)
            ax.tick_params(axis="x", rotation=30)
            for label in ax.get_xticklabels():
                label.set_ha("right")
        elif charts == "area":
            ax.fill_between(range(len(counts)), counts["count"], color="#8b5cf6", alpha=0.35)
            ax.plot(range(len(counts)), counts["count"], marker="o", color="#a78bfa", linewidth=2)
            ax.set_xticks(range(len(counts)))
            ax.set_xticklabels(counts[group_by], rotation=30, ha="right")
        else:
            sns.barplot(data=counts, x=group_by, y="count", hue=group_by, palette=palette, legend=False, ax=ax)
            ax.tick_params(axis="x", rotation=25)
            for label in ax.get_xticklabels():
                label.set_ha("right")

        ax.set_title(title, fontsize=13, fontweight="bold", color="#f4f4f5", pad=12)
        ax.tick_params(colors="#e4e4e7")
        ax.xaxis.label.set_color("#e4e4e7")
        ax.yaxis.label.set_color("#e4e4e7")
        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        for spine in ("bottom", "left"):
            ax.spines[spine].set_color("#52525b")

        fig.tight_layout()
        fig.savefig(filepath, bbox_inches="tight", facecolor=fig.get_facecolor())

    summary_text = ", ".join(f"{row[group_by]}: {row['count']}" for _, row in counts.iterrows())
    return (
        f"Chart generated ({title}). Breakdown — {summary_text}.",
        {"chart_url": f"/charts/{chart_id}"},
    )


@tool
def search_career_documents(
    config: RunnableConfig,
    query: Annotated[
        str, "Free-text search terms for a skill, project, metric, or requirement."
    ],
    filename: Annotated[
        str,
        "Exact uploaded filename to restrict the search; empty string searches all documents.",
    ] = "",
) -> str:
    """Search facts inside the user's uploaded career documents using a free-text query and an optional exact filename.

    Use ONLY when the user asks for specific details inside their uploaded resume, project reports, or job descriptions, such as skills, experience, projects, education, or metrics.

    Do NOT call this just to check which files are uploaded—that information is already in the system prompt—and do not use it for job-application tracking or general advice.
    """
    userid = config["configurable"]["user_id"]
    return retrieve_context(query, userid, filename=filename or None)


@tool
def analyze_jd_match(
    job_description: Annotated[
        str, "Full text or key requirements of the target job posting."
    ],
    config: RunnableConfig,
) -> str:
    """Fetch the user's uploaded resume context and pair it with a pasted job description so the assistant can identify matched skills, missing keywords, and alignment gaps.

    Use ONLY when the user provides a job description and asks how well their profile fits that specific role.

    Do NOT call this to summarize a resume, list uploaded files, or answer a question that has no target job description.
    """
    userid = config["configurable"]["user_id"]
    resume_context = retrieve_context(job_description, userid)

    if resume_context == "No context available":
        return "No uploaded resume found for this user. Ask the user to upload their resume first."

    return (
        f"CANDIDATE RESUME CONTEXT:\n{resume_context}\n\n"
        f"TARGET JOB DESCRIPTION:\n{job_description}\n\n"
        "Compare the candidate's actual resume context above against the job description. "
        "List: (1) Matched skills & projects with evidence, (2) Missing keywords or skill gaps, "
        "and (3) An honest overall fit verdict."
    )


@tool
def generate_interview_questions(
    target_role: Annotated[
        str, "Job title to practice for, e.g. 'Backend Developer'."
    ],
    config: RunnableConfig,
    focus_area: Annotated[
        str, "Interview emphasis: 'technical', 'system_design', or 'behavioral'."
    ] = "technical",
) -> str:
    """Fetch the user's uploaded experience and projects to build tailored mock interview questions for a target role and focus area.

    Use ONLY when the user asks to practice an interview or requests mock questions for a specific role.

    Do NOT call this for general career advice, to list uploaded files, or when the user has not named a role; it returns a clear 'no resume' message when no document context exists.
    """
    userid = config["configurable"]["user_id"]
    resume_context = retrieve_context(
        query=f"{target_role} {focus_area} experience project skills", user_id=userid
    )

    if resume_context == "No context available":
        return "No uploaded resume found for this user. Ask the user to upload their resume first."

    return (
        f"Target Role: \n{target_role}\n\n"
        f"Focus Area: \n{focus_area}\n\n"
        f"Resume Context: \n{resume_context}\n\n"
        f"Provide a set of questions based on the above information and from fetched resume. If resume has multiple experience in different fields then provide a set of 5 questions based on each experience. Follow the similar pattern in case of multiple projects.\n\n"
    )


@tool
def log_job_application(
    company: Annotated[str, "Company name, e.g. 'Amazon'."],
    role: Annotated[str, "Position title, e.g. 'AI/ML Intern'."],
    status: Annotated[
        Literal[
            "Applied",
            "Viewed",
            "Replied",
            "Assessment",
            "Interview",
            "Offer",
            "Rejected",
            "Ghosted",
            "Withdrawn",
            "To Be Sent",
            "In Progress",
        ],
        "Application status matching tracker values.",
    ],
    config: RunnableConfig,
    source: Annotated[str, "Where applied: 'LinkedIn', 'Cold Email', 'Indeed', 'Company Website', 'Wellfound', 'Naukri', 'Referral', or 'Other'."] = "",
    date_applied: Annotated[str, "Date applied; accepts YYYY-MM-DD or common forms such as '21 Oct'. If the year is omitted, the current year is used. Leave empty to use today."] = "",
    role_track: Annotated[str, "Track: 'AI/ML', 'Data', 'Software', 'UX/Design', 'Product/Biz', or 'Other'. Leave empty to auto-detect."] = "",
    contact_referral: Annotated[str, "Recruiter email, referrer name, or contact info."] = "",
    follow_up_date: Annotated[str, "Planned follow-up date; accepts YYYY-MM-DD or common forms such as '21 Oct'. If the year is omitted, the current year is used."] = "",
    job_link: Annotated[str, "URL of the job posting."] = "",
    notes: Annotated[str, "Extra notes, stipend details, or context."] = "",
) -> str:
    """Create or update one job application in the user's tracker with full metadata (source, date, track, contact, link, notes)."""
    resolved_date = resolve_applied_date(date_applied)
    result = upsert_job_application(
        user_id=config["configurable"]["user_id"],
        company=company,
        role=role,
        status=status,
        source=source,
        date_applied=resolved_date,
        role_track=role_track,
        contact_referral=contact_referral,
        follow_up_date=follow_up_date,
        job_link=job_link,
        notes=notes,
    )

    return (
        f"Saved in tracker -> {result['company']} | {result['role']} [{result['role_track']}] | "
        f"Status: {status} | Source: {source or 'N/A'} | Applied: {resolved_date}."
    )


def _filtered_applications_query(
    conn,
    userid: str,
    *,
    status_filter: str = "",
    role_track: str = "",
    company: str = "",
    source: str = "",
    applied_date_from: str = "",
    applied_date_to: str = "",
    updated_date_from: str = "",
    updated_date_to: str = "",
):
    """Base filtered query shared by row listing and SQL aggregation."""
    q = conn.query(JobApplication).filter(JobApplication.user_id == userid)
    if status_filter.lower() == "active":
        q = q.filter(~JobApplication.status.in_(["Rejected", "Ghosted", "Withdrawn"]))
    elif status_filter.strip():
        q = q.filter(JobApplication.status.ilike(status_filter.strip()))
    if role_track.strip():
        q = q.filter(JobApplication.role_track.ilike(role_track.strip()))
    if company.strip():
        q = q.filter(JobApplication.company.ilike(f"%{company.strip()}%"))
    if source.strip():
        q = q.filter(JobApplication.source.ilike(source.strip()))
    for field, start_value, end_value in (
        (JobApplication.date_applied, applied_date_from, applied_date_to),
        (JobApplication.updated_at, updated_date_from, updated_date_to),
    ):
        if start_value.strip():
            q = q.filter(field >= normalize_tracker_date(start_value))
        if end_value.strip():
            end_date = normalize_tracker_date(end_value)
            q = q.filter(field <= (end_date + " 23:59" if field is JobApplication.updated_at else end_date))
    return q


@tool
def get_application_stats(
    config: RunnableConfig,
    status_filter: Annotated[str, "Optional status filter (e.g. 'Applied', 'Interview') or 'active' to exclude Rejected/Ghosted/Withdrawn. Empty counts all."] = "",
    role_track: Annotated[str, "Optional track filter: 'AI/ML', 'Data', 'Software', 'UX/Design', 'Product/Biz', 'Other'."] = "",
    company: Annotated[str, "Optional case-insensitive company name search."] = "",
    source: Annotated[str, "Optional application source/portal filter, such as Gmail, LinkedIn, or Referral."] = "",
    applied_date_from: Annotated[str, "Optional inclusive start date for date_applied (YYYY-MM-DD)."] = "",
    applied_date_to: Annotated[str, "Optional inclusive end date for date_applied (YYYY-MM-DD)."] = "",
    updated_date_from: Annotated[str, "Optional inclusive start date for updated_at (YYYY-MM-DD)."] = "",
    updated_date_to: Annotated[str, "Optional inclusive end date for updated_at (YYYY-MM-DD)."] = "",
) -> str:
    """Exact tracker counts computed in SQL (COUNT + GROUP BY) — ALWAYS use this for totals, breakdowns, percentages, or success/response rates. Never count rows returned by get_job_application (it caps rows at 200-500, so manual counting undercounts). Optional filters scope the counts exactly as in get_job_application; submission counts use applied-date filters only, status-change counts use updated-date filters only."""
    userid = str(config["configurable"]["user_id"]).strip()
    filters = dict(
        status_filter=status_filter, role_track=role_track, company=company, source=source,
        applied_date_from=applied_date_from, applied_date_to=applied_date_to,
        updated_date_from=updated_date_from, updated_date_to=updated_date_to,
    )
    with sessionMaker() as conn:
        total = _filtered_applications_query(conn, userid, **filters).count()
        if not total:
            return "No matching job applications found in the tracker (exact total: 0)."
        by_status = (
            _filtered_applications_query(conn, userid, **filters)
            .with_entities(JobApplication.status, func.count(JobApplication.id))
            .group_by(JobApplication.status).order_by(func.count(JobApplication.id).desc()).all()
        )
        by_source = (
            _filtered_applications_query(conn, userid, **filters)
            .with_entities(JobApplication.source, func.count(JobApplication.id))
            .group_by(JobApplication.source).order_by(func.count(JobApplication.id).desc()).all()
        )
        by_track = (
            _filtered_applications_query(conn, userid, **filters)
            .with_entities(JobApplication.role_track, func.count(JobApplication.id))
            .group_by(JobApplication.role_track).order_by(func.count(JobApplication.id).desc()).all()
        )

    def _pct(n):
        return f"{(100.0 * n / total):.1f}%"

    lines = [f"EXACT TOTAL: {total} tracked application(s) match the filters."]
    lines.append("By status: " + ", ".join(f"{s or 'Unknown'}={n} ({_pct(n)})" for s, n in by_status))
    lines.append("By source: " + ", ".join(f"{s or 'Unknown'}={n} ({_pct(n)})" for s, n in by_source))
    lines.append("By role track: " + ", ".join(f"{s or 'Other'}={n} ({_pct(n)})" for s, n in by_track))
    responded = sum(n for s, n in by_status if (s or "") in {"Replied", "Assessment", "Interview", "Offer"})
    interviewing = sum(n for s, n in by_status if (s or "") in {"Interview", "Offer"})
    offers = sum(n for s, n in by_status if (s or "") == "Offer")
    lines.append(
        f"Response rate (Replied/Assessment/Interview/Offer): {responded} ({_pct(responded)}). "
        f"Interview-or-offer rate: {interviewing} ({_pct(interviewing)}). "
        f"Offer rate: {offers} ({_pct(offers)})."
    )
    lines.append("Report these exact numbers; do not recount or estimate totals from listed rows.")
    return "\n".join(lines)


@tool
def get_job_application(
    config: RunnableConfig,
    status_filter: Annotated[str, "Optional status filter (e.g. 'Applied', 'Replied', 'Assessment') or 'active' to hide Rejected/Ghosted/Withdrawn. Empty returns recent applications."] = "",
    role_track: Annotated[str, "Optional track filter: 'AI/ML', 'Data', 'Software', 'UX/Design', 'Product/Biz', 'Other'."] = "",
    company: Annotated[str, "Optional case-insensitive company name search."] = "",
    source: Annotated[str, "Optional application source filter, such as Gmail, LinkedIn, or Referral."] = "",
    applied_date_from: Annotated[str, "Optional inclusive start date for date_applied (YYYY-MM-DD)."] = "",
    applied_date_to: Annotated[str, "Optional inclusive end date for date_applied (YYYY-MM-DD)."] = "",
    updated_date_from: Annotated[str, "Optional inclusive start date for updated_at (YYYY-MM-DD)."] = "",
    updated_date_to: Annotated[str, "Optional inclusive end date for updated_at (YYYY-MM-DD)."] = "",
    limit: Annotated[int, "Maximum number of rows to return (default 200, maximum 500)."] = 200,
) -> str:
    """List tracked job applications with company, role, track, source, date applied, updated date, days elapsed, status, next action, and notes. Use applied date filters for applications submitted in a period and updated date filters for status changes or recently changed rows. Submission counts must use date_applied only; status update queries must use updated_at only. For totals, breakdowns, percentages, or success rates use get_application_stats instead — this tool caps returned rows (default 200, max 500), so counting its output undercounts."""
    userid = str(config["configurable"]["user_id"]).strip()

    with sessionMaker() as conn:
        q = _filtered_applications_query(
            conn, userid,
            status_filter=status_filter, role_track=role_track, company=company, source=source,
            applied_date_from=applied_date_from, applied_date_to=applied_date_to,
            updated_date_from=updated_date_from, updated_date_to=updated_date_to,
        )
        exact_total = q.count()
        rows = q.order_by(JobApplication.updated_at.desc()).limit(max(1, min(limit, 500))).all()

    if not rows:
        return "No matching job applications found in the tracker."

    lines = []
    for r in rows:
        days_str = ""
        date_display = r.date_applied or "-"
        if r.date_applied:
            try:
                normalized_date = normalize_tracker_date(r.date_applied)
                if normalized_date is None:
                    raise ValueError(f"Invalid date value: {r.date_applied!r}")
                date_display = normalized_date
                days = (today_ist() - date.fromisoformat(normalized_date)).days
                days_str = f" ({days}d ago)"
            except ValueError:
                pass
        next_act = _compute_next_action(r.status, r.date_applied)
        lines.append(
            f"- **{r.company}** | {r.role} [{r.role_track or 'Other'}] | "
            f"Status: {r.status} | Source: {r.source or '-'} | "
            f"Applied: {date_display}{days_str} | Updated: {r.updated_at or '-'} | Next: {next_act}"
            + (f" | Contact: {r.contact_referral}" if r.contact_referral else "")
            + (f" | Notes: {r.notes}" if r.notes else "")
        )

    capped = f" (showing {len(rows)} of {exact_total}; use get_application_stats for exact totals)" if exact_total > len(rows) else ""
    return f"TRACKED JOB APPLICATIONS ({exact_total} matching{capped}):\n" + "\n".join(lines)

@tool
def save_user_memories(config: RunnableConfig, fact: str, category: str = "general"):
    """Call the add_memory function to save or update a fact associated with a user's long-term memory."""

    if not fact.strip():
        return "No fact provided to save in memory."

    add_memory(user_id=config["configurable"]["user_id"], fact=fact, category=category)
    return f'Saved morning memory for user {config["configurable"]["user_id"]} with category "{category}".'


@tool
def delete_user_memories_tool(config: RunnableConfig    ):
    """Call the delete_user_memories function to delete all saved memory facts for a user."""
    delete_user_memories(user_id=config["configurable"]["user_id"])
    return f'Deleted all memories for user {config["configurable"]["user_id"]}.'


@tool
def delete_job_applications(
    config: RunnableConfig,
    company: Annotated[str, "Optional company name to match."] = "",
    role: Annotated[str, "Optional exact role title to delete only that role at the company."] = "",
    role_track: Annotated[str, "Optional exact role track filter, such as Software or Data."] = "",
    status: Annotated[str, "Optional exact application status filter, such as Interview or Rejected."] = "",
    source: Annotated[str, "Optional exact application source filter, such as Gmail or LinkedIn."] = "",
    applied_date_from: Annotated[str, "Optional inclusive start date for the application date (YYYY-MM-DD)."] = "",
    applied_date_to: Annotated[str, "Optional inclusive end date for the application date (YYYY-MM-DD)."] = "",
    updated_date_from: Annotated[str, "Optional inclusive start date for the last-updated date (YYYY-MM-DD)."] = "",
    updated_date_to: Annotated[str, "Optional inclusive end date for the last-updated date (YYYY-MM-DD)."] = "",
) -> str:
    """Delete job application entries matching all specified filters for the current user.

    Use only after the user clearly asks to delete application entries. At least
    one filter is required. Multiple filters are combined (AND), and date ranges
    are inclusive. With only a company filter, delete all entries for that company.
    """
    filters = {
        "company": company.strip(),
        "role": role.strip(),
        "role_track": role_track.strip(),
        "status": status.strip(),
        "source": source.strip(),
    }
    date_filter_values = {
        "applied_date_from": applied_date_from,
        "applied_date_to": applied_date_to,
        "updated_date_from": updated_date_from,
        "updated_date_to": updated_date_to,
    }
    try:
        filters.update(
            {
                key: normalize_tracker_date(value) or ""
                for key, value in date_filter_values.items()
            }
        )
    except ValueError as exc:
        return f"Invalid date filter: {exc}"

    if not any(filters.values()):
        return (
            "No entries were deleted. Provide at least one filter, such as "
            "company, status, role, source, role track, or date range."
        )
    for start_key, end_key in (
        ("applied_date_from", "applied_date_to"),
        ("updated_date_from", "updated_date_to"),
    ):
        start = filters[start_key]
        end = filters[end_key]
        if start and end and start > end:
            return f"Invalid date range: {start_key} must be on or before {end_key}."

    user_id = str(config["configurable"]["user_id"]).strip()
    with sessionMaker() as conn:
        query = conn.query(JobApplication).filter(JobApplication.user_id == user_id)
        if filters["role_track"]:
            query = query.filter(JobApplication.role_track.ilike(filters["role_track"]))
        if filters["status"]:
            query = query.filter(JobApplication.status.ilike(filters["status"]))
        if filters["source"]:
            query = query.filter(JobApplication.source.ilike(filters["source"]))

        rows = query.all()
        matching_rows = [
            row
            for row in rows
            if application_matches_delete_filters(
                company=row.company or "",
                role=row.role or "",
                role_track=row.role_track or "",
                status=row.status or "",
                source=row.source or "",
                date_applied=row.date_applied,
                updated_at=row.updated_at,
                filters=filters,
            )
        ]

        if not matching_rows:
            criteria = ", ".join(
                f"{key}={value}"
                for key, value in filters.items()
                if value
            )
            return f"No matching job application entries found ({criteria})."

        deleted_names = sorted(
            {
                f"{row.company} | {row.role}"
                for row in matching_rows
            },
            key=str.casefold,
        )
        for row in matching_rows:
            conn.delete(row)
        conn.commit()

    criteria = ", ".join(f"{key}={value}" for key, value in filters.items() if value)
    return (
        f"Deleted {len(matching_rows)} job application entry(ies) matching "
        f"({criteria}): " + "; ".join(deleted_names)
    )


def _bulk_matching_rows(conn, user_id: str, filters: dict) -> list:
    query = conn.query(JobApplication).filter(JobApplication.user_id == user_id)
    if filters.get("current_status"):
        query = query.filter(JobApplication.status.ilike(filters["current_status"]))
    if filters.get("source"):
        query = query.filter(JobApplication.source.ilike(filters["source"]))
    if filters.get("role_track"):
        query = query.filter(JobApplication.role_track.ilike(filters["role_track"]))
    if filters.get("applied_before"):
        query = query.filter(JobApplication.date_applied < filters["applied_before"])
    if filters.get("applied_after"):
        query = query.filter(JobApplication.date_applied > filters["applied_after"])
    rows = query.all()
    if filters.get("company"):
        rows = [
            row
            for row in rows
            if companies_match(row.company or "", filters["company"])
        ]
    return rows


@tool
def bulk_update_applications(
    config: RunnableConfig,
    new_status: Annotated[
        Literal[
            "Applied",
            "Viewed",
            "Replied",
            "Assessment",
            "Interview",
            "Offer",
            "Rejected",
            "Ghosted",
            "Withdrawn",
            "To Be Sent",
            "In Progress",
        ],
        "Status to set on every matching application.",
    ],
    current_status: Annotated[str, "Only applications currently in this status, e.g. 'Applied'. Empty for any status."] = "",
    company: Annotated[str, "Only applications at this company (fuzzy match). Empty for any company."] = "",
    source: Annotated[str, "Only applications from this source, e.g. 'LinkedIn' or 'Referral'. Empty for any source."] = "",
    role_track: Annotated[str, "Only applications in this track: 'AI/ML', 'Data', 'Software', 'UX/Design', 'Product/Biz', 'Other'. Empty for any track."] = "",
    applied_before: Annotated[str, "Only applications applied before this date (YYYY-MM-DD, exclusive). Empty for no lower bound."] = "",
    applied_after: Annotated[str, "Only applications applied after this date (YYYY-MM-DD, exclusive). Empty for no upper bound."] = "",
    execute: Annotated[bool, "False (default) only previews how many applications match. Pass True ONLY after the user explicitly confirmed the preview count in their previous message."] = False,
) -> str:
    """Bulk-update the status of many tracked applications at once, e.g. mark every old 'Applied' application before a date as 'Ghosted'.

    Two-step flow, always:
    1. Call with execute=False to preview how many applications match and show a sample.
    2. Tell the user the count and ask for explicit confirmation.
    3. Only after the user confirms, call again with the same filters, execute=True,
       and the same new_status.

    At least one filter (current_status, company, source, role_track,
    applied_before, applied_after) is required. Matching is done in a single
    database update, so large batches (130+ rows) are fine.
    """
    user_id = str(config["configurable"]["user_id"]).strip()
    filters = {
        "current_status": current_status.strip(),
        "company": company.strip(),
        "source": source.strip(),
        "role_track": role_track.strip(),
        "applied_before": "",
        "applied_after": "",
    }
    try:
        filters["applied_before"] = normalize_tracker_date(applied_before) or ""
        filters["applied_after"] = normalize_tracker_date(applied_after) or ""
    except ValueError as exc:
        return f"Invalid date filter: {exc}"

    if not any(filters.values()):
        return (
            "No applications were changed. Provide at least one filter, such as "
            "current status, company, source, role track, or applied-date range, "
            "so the update does not touch the whole tracker."
        )
    if (
        filters["applied_before"]
        and filters["applied_after"]
        and filters["applied_after"] >= filters["applied_before"]
    ):
        return "Invalid date range: the 'applied after' date must be before the 'applied before' date."
    if filters["current_status"].casefold() == new_status.casefold():
        return f"Those applications are already marked '{new_status}', so nothing needs to change."

    criteria = ", ".join(
        f"{key.replace('_', ' ')}={value}" for key, value in filters.items() if value
    )

    with sessionMaker() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:user_id, 0))"),
            {"user_id": user_id},
        )
        matching_rows = _bulk_matching_rows(conn, user_id, filters)
        count = len(matching_rows)

        if count == 0:
            return f"No applications match ({criteria})."

        if not execute:
            sample = "; ".join(
                f"{row.company} | {row.role}" for row in matching_rows[:10]
            )
            return (
                f"Preview only — no changes made yet. {count} application(s) match "
                f"({criteria}) and would be set to '{new_status}'. "
                f"Examples: {sample}. Ask the user to confirm before calling again "
                f"with execute=True."
            )

        now_time = datetime.now().strftime("%Y-%m-%d %H:%M")
        ids = [row.id for row in matching_rows]
        result = conn.execute(
            sa_update(JobApplication)
            .where(JobApplication.id.in_(ids))
            .values(status=new_status, updated_at=now_time)
            .execution_options(synchronize_session=False)
        )
        conn.commit()
        updated = result.rowcount if result.rowcount is not None else count

    return (
        f"Updated {updated} application(s) to '{new_status}' matching ({criteria})."
    )


def delete_user_jobs(user_id: str):
    with sessionMaker() as conn:
        conn.query(JobApplication).filter(
            JobApplication.user_id == str(user_id).strip()
        ).delete()
        conn.commit()
