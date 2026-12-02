"""Read-only admin pages for the brain coach question bank and user statistics."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqladmin import BaseView, expose
from sqlalchemy import distinct, func, or_, select
from starlette.requests import Request

from core.database import AsyncSessionLocal
from models.brain_coach import BrainCoachQuestions as Question
from models.brain_coach import BrainCoachResponses as Response
from models.brain_coach import QuestionTranslations as Translation
from models.organization import Organization
from models.user import User
from scripts.utils import get_iso_language

PAGE_SIZE = 50
LOW_REMAINING_THRESHOLD = 30
# Minimum answers before a user can rank as a top performer (one lucky answer is not 100% skill)
MIN_ANSWERS_FOR_RANKING = 20
PERIODS = {"7": "Last 7 days", "30": "Last 30 days", "90": "Last 90 days", "all": "All time"}
NONE_LABEL = "(none)"


def _int_param(request: Request, name: str, default=None):
    try:
        return int(request.query_params.get(name, ""))
    except ValueError:
        return default


def _percent(score, max_score):
    return round(100 * (score or 0) / max_score) if max_score else None


async def _pool_sizes(db):
    """{(language, category): number of questions}, i.e. what a session can draw from."""
    rows = await db.execute(
        select(Translation.language, Question.category, func.count(distinct(Question.id)))
        .join(Question, Question.id == Translation.question_id)
        .where(Question.category.isnot(None))
        .group_by(Translation.language, Question.category)
    )
    return {(language, category): count for language, category, count in rows}


class BrainCoachQuestionBankView(BaseView):
    name = "Question Bank"
    icon = "fa-solid fa-book-open"
    category = "Brain Coach"
    category_icon = "fa-solid fa-brain"

    @expose("/brain-coach/questions", identity="brain-coach-questions", methods=["GET"])
    async def questions(self, request: Request):
        params = request.query_params
        filters = {k: params.get(k, "").strip() for k in ("language", "category", "type", "difficulty", "q")}

        async with AsyncSessionLocal() as db:
            pools = await _pool_sizes(db)
            languages = sorted((await db.execute(select(distinct(Translation.language)))).scalars().all())
            if filters["language"] not in languages:
                filters["language"] = "en" if "en" in languages else (languages[0] if languages else "")

            async def options(column):
                values = (await db.execute(select(distinct(column)))).scalars().all()
                return sorted(v for v in values if v)

            categories = await options(Question.category)
            types = await options(Translation.question_type)
            difficulties = await options(Question.difficulty)

            conditions = [Translation.language == filters["language"]]
            if filters["category"]:
                conditions.append(Question.category == filters["category"])
            if filters["type"]:
                conditions.append(Translation.question_type == filters["type"])
            if filters["difficulty"]:
                conditions.append(Question.difficulty == filters["difficulty"])
            if filters["q"]:
                conditions.append(or_(*(
                    column.icontains(filters["q"], autoescape=True)
                    for column in (Translation.question_text, Translation.expected_answer, Translation.theme, Question.code)
                )))

            def base(*columns):
                return select(*columns).select_from(Question).join(Translation, Translation.question_id == Question.id)

            total = (await db.execute(base(func.count()).where(*conditions))).scalar_one()
            pages = max(1, -(-total // PAGE_SIZE))
            page = min(max(_int_param(request, "page", 1), 1), pages)
            rows = (await db.execute(
                base(Question, Translation).where(*conditions)
                .order_by(Question.category, Question.id)
                .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
            )).all()

            breakdown = (await db.execute(
                base(Question.category, Translation.question_type, func.count())
                .where(Translation.language == filters["language"])
                .group_by(Question.category, Translation.question_type)
                .order_by(Question.category, Translation.question_type)
            )).all()

        types_by_category = defaultdict(list)
        for category, question_type, count in breakdown:
            types_by_category[category or NONE_LABEL].append((question_type, count))

        return await self.templates.TemplateResponse(request, "brain_coach_questions.html", {
            "filters": filters, "languages": languages, "categories": categories, "types": types,
            "difficulties": difficulties, "rows": rows, "total": total, "page": page, "pages": pages,
            "pools": pools, "types_by_category": dict(types_by_category),
            "threshold": LOW_REMAINING_THRESHOLD,
        })


class BrainCoachStatsView(BaseView):
    name = "User Statistics"
    icon = "fa-solid fa-chart-line"
    category = "Brain Coach"
    category_icon = "fa-solid fa-brain"

    @expose("/brain-coach/stats", identity="brain-coach-stats", methods=["GET"])
    async def stats(self, request: Request):
        period = request.query_params.get("period", "30")
        if period not in PERIODS:
            period = "30"
        org_id = _int_param(request, "organization_id")
        threshold = max(_int_param(request, "threshold", LOW_REMAINING_THRESHOLD), 1)

        org_filter = [User.organization_id == org_id] if org_id else []
        period_filter = list(org_filter)
        if period != "all":
            period_filter.append(Response.created >= datetime.now(timezone.utc) - timedelta(days=int(period)))

        def responses(*columns):
            return (
                select(*columns).select_from(Response)
                .join(User, User.id == Response.user_id)
                .join(Question, Question.id == Response.question_id)
            )

        answers = func.count(Response.id)
        sessions = func.count(distinct(Response.session_id))
        score = func.sum(Response.score)
        max_score = func.sum(func.coalesce(Question.max_score, 1))

        async with AsyncSessionLocal() as db:
            orgs = (await db.execute(select(Organization).order_by(Organization.name))).scalars().all()

            # Activity and performance, limited to the selected period
            activity = (await db.execute(
                responses(Response.user_id, answers, sessions, score, max_score, func.max(Response.created))
                .where(*period_filter).group_by(Response.user_id)
            )).all()
            by_category = (await db.execute(
                responses(Question.category, answers, sessions, func.count(distinct(Response.user_id)), score, max_score)
                .where(*period_filter).group_by(Question.category).order_by(Question.category)
            )).all()

            # Remaining questions are always all-time: an answered question is never served again
            pools = await _pool_sizes(db)
            answered = (await db.execute(
                responses(Response.user_id, Question.category, Translation.language, func.count(distinct(Question.id)))
                .join(Translation, Translation.question_id == Question.id)
                .where(Question.category.isnot(None), *org_filter)
                .group_by(Response.user_id, Question.category, Translation.language)
            )).all()
            played = (await db.execute(
                responses(Response.user_id, Question.category)
                .where(Question.category.isnot(None), *org_filter).distinct()
            )).all()
            user_ids = {user_id for user_id, _ in played} | {row[0] for row in activity}
            users = {
                u.id: u for u in
                (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()
            }

        # Same language rule as the question retrieval tools
        languages = {uid: get_iso_language(u.preferred_consultation_language) for uid, u in users.items()}
        answered_counts = {(uid, category, language): count for uid, category, language, count in answered}

        remaining = defaultdict(dict)
        alerts = []
        for user_id, category in played:
            language = languages[user_id]
            total = pools.get((language, category), 0)
            left = total - answered_counts.get((user_id, category, language), 0)
            remaining[user_id][category] = left
            if left < threshold:
                alerts.append({
                    "user": users[user_id], "category": category, "language": language,
                    "remaining": left, "total": total,
                })
        alerts.sort(key=lambda a: (a["remaining"], a["user"].id, a["category"]))

        all_languages = sorted({language for language, _ in pools})
        all_categories = sorted({category for _, category in pools})
        shortages = [
            {"language": language, "category": category, "total": pools.get((language, category), 0)}
            for language in all_languages for category in all_categories
            if pools.get((language, category), 0) < threshold
        ]

        stats = {
            uid: {
                "answers": n, "sessions": s, "score": _percent(got, possible), "last": last,
            }
            for uid, n, s, got, possible, last in activity
        }
        rows = [
            {
                "user": user, "language": languages[uid], "remaining": remaining.get(uid, {}),
                **stats.get(uid, {"answers": 0, "sessions": 0, "score": None, "last": None}),
            }
            for uid, user in users.items()
        ]
        rows.sort(key=lambda r: (-r["sessions"], -r["answers"], r["user"].id))

        most_active = [r for r in rows if r["answers"]][:5]
        top_performers = sorted(
            (r for r in rows if r["answers"] >= MIN_ANSWERS_FOR_RANKING and r["score"] is not None),
            key=lambda r: (-r["score"], -r["answers"], r["user"].id),
        )[:5]

        totals = {
            "users": len(activity),
            "answers": sum(row[1] for row in activity),
            "sessions": sum(row[2] for row in activity),
            "score": _percent(sum(row[3] or 0 for row in activity), sum(row[4] or 0 for row in activity)),
        }
        categories = [
            {"category": category or NONE_LABEL, "answers": n, "sessions": s, "users": u, "score": _percent(got, possible)}
            for category, n, s, u, got, possible in by_category
        ]

        return await self.templates.TemplateResponse(request, "brain_coach_stats.html", {
            "periods": PERIODS, "period": period, "orgs": orgs, "org_id": org_id, "threshold": threshold,
            "totals": totals, "categories": categories, "most_active": most_active,
            "top_performers": top_performers, "min_answers": MIN_ANSWERS_FOR_RANKING,
            "alerts": alerts, "shortages": shortages, "rows": rows, "remaining_categories": all_categories,
        })
