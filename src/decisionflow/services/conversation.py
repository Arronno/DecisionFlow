"""Complete raw turns and versioned, explicitly lossy extractive summaries."""

import json
from uuid import UUID

from sqlalchemy import String, func, select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from decisionflow.persistence.models import ConversationSummary, ConversationTurn, Run, Thread
from decisionflow.services.memory import selected


async def snapshot(
    session: AsyncSession, project_id: UUID, thread_id: UUID, question: str
) -> dict[str, object]:
    turns = (
        await session.execute(
            select(
                ConversationTurn,
                Run.status,
                type_coerce(Run.result["report"]["executive_summary"].astext, String),
            )
            .join(Run, Run.id == ConversationTurn.run_id)
            .where(
                ConversationTurn.project_id == project_id,
                ConversationTurn.thread_id == thread_id,
            )
            .order_by(ConversationTurn.sequence.desc())
            .limit(4)
        )
    ).all()
    summary = await session.scalar(
        select(ConversationSummary)
        .where(
            ConversationSummary.project_id == project_id,
            ConversationSummary.thread_id == thread_id,
        )
        .order_by(ConversationSummary.version.desc())
        .limit(1)
    )
    return {
        "memories": await selected(session, project_id, question),
        "recent_turns": [
            {
                "run_id": str(t.run_id),
                "sequence": t.sequence,
                "user": t.user_text,
                "assistant": latest_summary or t.assistant_text,
                "review_status": review_status,
            }
            for t, review_status, latest_summary in reversed(turns)
        ],
        "summary": {
            "id": str(summary.id),
            "version": summary.version,
            "through_sequence": summary.through_sequence,
            "text": summary.content,
            "lossy": True,
        }
        if summary
        else None,
    }


async def record(session: AsyncSession, run: Run, assistant_text: str) -> None:
    """Called in the fenced report transaction; a replay never duplicates a turn."""
    await session.scalar(
        select(Thread)
        .where(Thread.id == run.thread_id, Thread.project_id == run.project_id)
        .with_for_update()
    )
    if await session.scalar(select(ConversationTurn.id).where(ConversationTurn.run_id == run.id)):
        return
    count = await session.scalar(
        select(func.coalesce(func.max(ConversationTurn.sequence), 0)).where(
            ConversationTurn.thread_id == run.thread_id
        )
    )
    sequence = int(count or 0) + 1
    session.add(
        ConversationTurn(
            project_id=run.project_id,
            thread_id=run.thread_id,
            run_id=run.id,
            sequence=sequence,
            user_text=run.question,
            assistant_text=assistant_text,
        )
    )
    await session.flush()
    # Compression only starts after six complete turns; retain latest four verbatim.
    if sequence < 6:
        return
    through = sequence - 4
    previous = await session.scalar(
        select(ConversationSummary)
        .where(ConversationSummary.thread_id == run.thread_id)
        .order_by(ConversationSummary.version.desc())
        .limit(1)
    )
    older = (
        await session.execute(
            select(
                ConversationTurn,
                type_coerce(Run.result["report"]["executive_summary"].astext, String),
            )
            .join(Run, Run.id == ConversationTurn.run_id)
            .where(
                ConversationTurn.thread_id == run.thread_id, ConversationTurn.sequence <= through
            )
            .order_by(ConversationTurn.sequence.desc())
            .limit(20)
        )
    ).all()
    # Preserve exact quoted user text and IDs where space permits; omit whole entries.
    # Raw turns and canonical reports remain the authority, not this lossy convenience.
    entries: list[dict[str, object]] = []
    for turn, latest_summary in older:
        entry = {
            "sequence": turn.sequence,
            "run_id": str(turn.run_id),
            "user": turn.user_text,
            "assistant": latest_summary or turn.assistant_text,
        }
        candidate = json.dumps(
            {
                "method": "extractive-turn-quotes-v1",
                "covered_through": through,
                "omitted_turns": through - len(entries) - 1,
                "turns": [entry, *entries],
            },
            ensure_ascii=True,
        )
        if len(candidate.encode()) <= 2000:
            entries.insert(0, entry)
    content = json.dumps(
        {
            "method": "extractive-turn-quotes-v1",
            "covered_through": through,
            "omitted_turns": through - len(entries),
            "turns": entries,
        },
        ensure_ascii=True,
    )
    session.add(
        ConversationSummary(
            project_id=run.project_id,
            thread_id=run.thread_id,
            version=previous.version + 1 if previous else 1,
            through_sequence=through,
            content=content,
        )
    )
