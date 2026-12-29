"""Dynamic time-based motivational slogan engine (128 unique slogans across 4 daily slots).

Slots:
- 06:00 ("06" / "morning"): Morning motivation (32 slogans)
- 12:00 ("12" / "afternoon"): Afternoon motivation (32 slogans)
- 15:00 ("15" / "productivity"): Afternoon productivity (32 slogans)
- 18:00 ("18" / "evening"): Evening study & revision (32 slogans)

Tracks recently sent slogan IDs per user and slot in MongoDB/PostgreSQL so
students do not receive repetitive reminders.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
from typing import Any

from core.db import get_db, utc_now

SLOGAN_BANK: dict[str, list[dict[str, str]]] = {
    "morning": [
        {"id": "m01", "title": "Good morning, study buddy", "message": "Your morning study plan is ready. Start with one chapter while your mind is fresh."},
        {"id": "m02", "title": "Morning study check-in", "message": "A quiet 30-minute reading session now makes the rest of your day much easier."},
        {"id": "m03", "title": "Ready for today's study session?", "message": "Open your StudyGenie notes and pick one key topic to begin."},
        {"id": "m04", "title": "Time for your 6 AM study block", "message": "One focused hour this morning can cover your toughest chapter."},
        {"id": "m05", "title": "Fresh start this morning", "message": "Review your saved summary notes for 20 minutes to build momentum."},
        {"id": "m06", "title": "Morning revision reminder", "message": "Going over yesterday's concepts right now helps lock them into memory."},
        {"id": "m07", "title": "Plan your morning study goal", "message": "Choose one subject from your Study Planner and finish the first task."},
        {"id": "m08", "title": "Start light with flashcards", "message": "Even 10 flashcards with your morning tea gets your study routine moving."},
        {"id": "m09", "title": "New day, steady progress", "message": "Small daily study sessions add up smoothly before exam week."},
        {"id": "m10", "title": "Your textbook notes are waiting", "message": "Give your uploaded PDF 25 quiet minutes before the day gets busy."},
        {"id": "m11", "title": "Calm morning focus time", "message": "A distraction-free morning session builds clear understanding and confidence."},
        {"id": "m12", "title": "Ease into studying today", "message": "Every page you read this morning saves time later in the week."},
        {"id": "m13", "title": "Morning learning check-in", "message": "Open StudyGenie AI to review your study tasks for today."},
        {"id": "m14", "title": "Pick one topic to master", "message": "Focus on one challenging concept first while your concentration is high."},
        {"id": "m15", "title": "Morning reading reminder", "message": "Reading through your key definitions now keeps your syllabus on track."},
        {"id": "m16", "title": "Keep your study habit going", "message": "Showing up consistently each morning makes exam preparation simpler."},
        {"id": "m17", "title": "Warm up with quick recall", "message": "Try 5 quick flashcards in StudyGenie to wake up your memory."},
        {"id": "m18", "title": "6 AM study schedule reminder", "message": "Your planned morning block is open. Begin whenever you are ready."},
        {"id": "m19", "title": "One step closer today", "message": "You do not need to finish everything—just understand one section clearly."},
        {"id": "m20", "title": "Tackle the hard topic early", "message": "Finishing your toughest lesson before noon frees up the rest of your day."},
        {"id": "m21", "title": "Start sharp with StudyGenie", "message": "Open your latest study notes and highlight the main takeaways."},
        {"id": "m22", "title": "Formula review time", "message": "Mornings are great for reviewing formulas, diagrams, and definitions."},
        {"id": "m23", "title": "Quiet morning study window", "message": "Use this peaceful hour for steady revision at your own pace."},
        {"id": "m24", "title": "Quick morning practice quiz", "message": "Answer 5 short practice questions to warm up for today's study."},
        {"id": "m25", "title": "Daily study reminder", "message": "One focused block this morning helps keep your exam goals on schedule."},
        {"id": "m26", "title": "Check today's study planner", "message": "Open your plan and mark off the first task when you complete it."},
        {"id": "m27", "title": "Ready to review your notes?", "message": "Your study materials are organized and ready in StudyGenie AI."},
        {"id": "m28", "title": "Uninterrupted study time", "message": "Try a calm 30-minute focus session with your notes open."},
        {"id": "m29", "title": "First revision of the day", "message": "Skim your summary sheet once to refresh key points before classes."},
        {"id": "m30", "title": "Steady morning progress", "message": "Take one calm step forward in your syllabus this morning."},
        {"id": "m31", "title": "Prepare early, stress less", "message": "Starting revision early makes exam week feel much more manageable."},
        {"id": "m32", "title": "Morning study routine", "message": "Spend a few focused minutes reviewing today's priority topic."},
    ],
    "afternoon": [
        {"id": "a01", "title": "Midday study check-in", "message": "Taking a quick afternoon break? Open your notes for a 20-minute review."},
        {"id": "a02", "title": "Afternoon study reminder", "message": "Check how today's top topic is going and continue where you left off."},
        {"id": "a03", "title": "12 PM study pause", "message": "Set aside 20 focused minutes in StudyGenie to keep your syllabus moving."},
        {"id": "a04", "title": "Back from lunch break?", "message": "Whenever you feel ready, review one short section of your notes."},
        {"id": "a05", "title": "Keep your afternoon on track", "message": "One steady afternoon study session helps finish today's plan smoothly."},
        {"id": "a06", "title": "Quick midday progress check", "message": "Open your Study Planner and review what is left for today."},
        {"id": "a07", "title": "Midday revision block", "message": "Reading two key sections from your notes now reinforces morning learning."},
        {"id": "a08", "title": "Stay steady with your goals", "message": "Every concept you clarify today lowers stress before upcoming exams."},
        {"id": "a09", "title": "Afternoon quiz practice", "message": "Try a short practice quiz in StudyGenie to check your understanding."},
        {"id": "a10", "title": "Break time wrap-up", "message": "Ready to resume? Review 10 flashcards in just a few minutes."},
        {"id": "a11", "title": "Afternoon learning reminder", "message": "Grab some water and spend 25 calm minutes on your next planned topic."},
        {"id": "a12", "title": "Revisit your uploaded PDF", "message": "Your PDF notes and summary points are ready for a quick afternoon read."},
        {"id": "a13", "title": "12 PM checkpoint", "message": "Even a short 25-minute revision keeps your daily momentum steady."},
        {"id": "a14", "title": "Invest time in your studies", "message": "A brief afternoon session strengthens the topics you started earlier."},
        {"id": "a15", "title": "Short afternoon review", "message": "Cover one small topic now so your evening feels lighter."},
        {"id": "a16", "title": "Finish tasks early today", "message": "Knock out one study task this afternoon and enjoy a relaxed evening."},
        {"id": "a17", "title": "Try a practice quiz", "message": "Test your recall on a recent chapter in the StudyGenie Quiz Generator."},
        {"id": "a18", "title": "Daily study consistency", "message": "Showing up for a short midday session keeps your routine strong."},
        {"id": "a19", "title": "Your AI Tutor is ready", "message": "Have a question from class? Ask your StudyGenie tutor for a clear explanation."},
        {"id": "a20", "title": "Steady midday practice", "message": "Working through a few practice questions now improves exam readiness."},
        {"id": "a21", "title": "One page at a time", "message": "You do not need a marathon—open one chapter and read one clear page."},
        {"id": "a22", "title": "Midday reset", "message": "Had a slow morning? Restart calmly with a 20-minute study block now."},
        {"id": "a23", "title": "Quick afternoon revision", "message": "Start a short focus timer in StudyGenie and complete one small goal."},
        {"id": "a24", "title": "Stay on pace today", "message": "Complete one study block this afternoon to keep your weekly plan balanced."},
        {"id": "a25", "title": "Quick flashcard review", "message": "Review 5 saved flashcards now for easy active recall."},
        {"id": "a26", "title": "Build your subject skills", "message": "Spending 30 minutes practicing core concepts pays off over the semester."},
        {"id": "a27", "title": "Move through your syllabus", "message": "Pick up where you paused earlier and complete one more subtopic."},
        {"id": "a28", "title": "Practice active recall", "message": "Summarize one tricky idea to your AI Tutor to check if it sticks."},
        {"id": "a29", "title": "Stay connected to your plan", "message": "Check your next scheduled lesson inside StudyGenie AI."},
        {"id": "a30", "title": "25-minute focus session", "message": "A short Pomodoro block right now can finish an entire topic."},
        {"id": "a31", "title": "Strengthen your memory", "message": "Revisiting concepts at midday moves them into long-term memory."},
        {"id": "a32", "title": "Afternoon study buddy note", "message": "Take a breath, open your notes, and make steady progress this afternoon."},
    ],
    "productivity": [
        {"id": "p01", "title": "3 PM focus reminder", "message": "Good time for a short study sprint. Review one topic or deck of cards."},
        {"id": "p02", "title": "Afternoon focus session", "message": "Spend 25 minutes on active recall to beat the mid-afternoon slump."},
        {"id": "p03", "title": "Refresh and revise", "message": "Drink some water and work through one concept in your notes."},
        {"id": "p04", "title": "Time for deep focus", "message": "Close extra tabs and give one subject 30 uninterrupted minutes."},
        {"id": "p05", "title": "Build steady mastery", "message": "Focused afternoon practice helps turn difficult chapters into strengths."},
        {"id": "p06", "title": "Afternoon study goal", "message": "Try reading one short topic followed by a quick 5-question quiz."},
        {"id": "p07", "title": "3 PM study check-in", "message": "A calm hour this afternoon saves late-night cramming before exams."},
        {"id": "p08", "title": "Practice a few MCQs", "message": "Answering multiple-choice questions is one of the best ways to revise."},
        {"id": "p09", "title": "Focused reading window", "message": "Mute distractions for 25 minutes and review your StudyGenie notes."},
        {"id": "p10", "title": "Work through one tricky topic", "message": "Break down a tough concept you have been postponing this week."},
        {"id": "p11", "title": "Short walk, then revise", "message": "Stretch for five minutes and come back to your flashcards refreshed."},
        {"id": "p12", "title": "Consistency builds results", "message": "A regular 3 PM revision habit keeps every subject manageable."},
        {"id": "p13", "title": "Quick flashcard round", "message": "Flip through 10 flashcards in StudyGenie to sharpen your recall."},
        {"id": "p14", "title": "Clear a doubt right now", "message": "Ask your StudyGenie AI Tutor to explain any confusing section simply."},
        {"id": "p15", "title": "Explain it in your own words", "message": "Summarizing one paragraph from memory helps you retain it much longer."},
        {"id": "p16", "title": "Mid-afternoon study reminder", "message": "There is still plenty of time to make solid progress on today's plan."},
        {"id": "p17", "title": "Review a weaker topic", "message": "Check your Study Planner to revisit the topic that needs extra practice."},
        {"id": "p18", "title": "Keep your momentum steady", "message": "Stack one more small study win this afternoon."},
        {"id": "p19", "title": "One chapter closer", "message": "Finishing chapters steadily keeps exam preparation calm and organized."},
        {"id": "p20", "title": "Focused afternoon revision", "message": "Spend a calm 30 minutes practicing past questions or summaries."},
        {"id": "p21", "title": "Wrap up today's key task", "message": "Give 40 minutes to your top planned item so your evening stays free."},
        {"id": "p22", "title": "Build confidence early", "message": "Steady afternoon preparation makes exams feel much more familiar."},
        {"id": "p23", "title": "Quick study refresh", "message": "Hydrate, sit comfortably, and run a short quiz in StudyGenie AI."},
        {"id": "p24", "title": "Stay prepared ahead of time", "message": "Consistent notes review today means less pressure before deadlines."},
        {"id": "p25", "title": "3 PM concept review", "message": "Pick one important definition or formula to review right now."},
        {"id": "p26", "title": "Gentle study reminder", "message": "Even 20 focused minutes right now keeps your study plan on track."},
        {"id": "p27", "title": "Daily practice makes it easier", "message": "Turn this afternoon into calm progress with one short task."},
        {"id": "p28", "title": "Spaced revision time", "message": "Revising a familiar chapter briefly helps prevent forgetting."},
        {"id": "p29", "title": "Keep your study streak", "message": "Complete one task today to keep your StudyGenie streak moving."},
        {"id": "p30", "title": "Start with five minutes", "message": "Opening your notes for just five minutes often builds natural focus."},
        {"id": "p31", "title": "Afternoon encouragement", "message": "You are making real progress. Let's finish today's afternoon target."},
        {"id": "p32", "title": "Focused 25-minute block", "message": "Set a short timer and finish one clean study unit."},
    ],
    "evening": [
        {"id": "e01", "title": "Evening revision reminder", "message": "A calm evening recap helps lock today's study notes into memory."},
        {"id": "e02", "title": "6 PM revision check-in", "message": "Go over what you studied earlier so it stays fresh overnight."},
        {"id": "e03", "title": "Finish today's study plan", "message": "Spend 25 focused minutes reviewing your notes to close out today well."},
        {"id": "e04", "title": "Quick evening practice quiz", "message": "One short quiz in StudyGenie turns today's reading into lasting recall."},
        {"id": "e05", "title": "Evening recap before rest", "message": "Reviewing key points before sleep supports stronger memory retention."},
        {"id": "e06", "title": "Protect your daily streak", "message": "Complete one quick revision session or flashcard set this evening."},
        {"id": "e07", "title": "Evening topic check-in", "message": "Spend a few minutes revisiting any topic that felt unclear today."},
        {"id": "e08", "title": "Close the day smoothly", "message": "A calm 30-minute review lets you relax later with peace of mind."},
        {"id": "e09", "title": "Evening study checklist", "message": "Tick off your last revision item before taking your evening break."},
        {"id": "e10", "title": "Notes and flashcards recap", "message": "Skim your generated notes and review 5 flashcards in StudyGenie."},
        {"id": "e11", "title": "Steady evening habit", "message": "Checking in each evening keeps your exam preparation consistent."},
        {"id": "e12", "title": "6 PM study reminder", "message": "Grab a drink of water and settle in for one relaxed revision round."},
        {"id": "e13", "title": "Revision helps retention", "message": "A short evening review significantly strengthens what you learned today."},
        {"id": "e14", "title": "Review today, plan tomorrow", "message": "Scan today's notes and check tomorrow's schedule in Study Planner."},
        {"id": "e15", "title": "One task before dinner", "message": "Complete a short study block now and enjoy the rest of your evening."},
        {"id": "e16", "title": "Quick evening progress check", "message": "Open StudyGenie to review how today's goals went."},
        {"id": "e17", "title": "Strengthen weaker areas", "message": "Re-attempt a question set you found tricky earlier today."},
        {"id": "e18", "title": "Ask your evening doubt", "message": "Clear up any remaining questions with the AI Tutor before tomorrow."},
        {"id": "e19", "title": "Even 15 minutes helps", "message": "A short, focused evening review keeps your routine unbroken."},
        {"id": "e20", "title": "Evening flashcard review", "message": "Go through your due flashcards and save tricky ones for tomorrow."},
        {"id": "e21", "title": "Make today's study stick", "message": "Brief evening revision builds confidence steadily across the term."},
        {"id": "e22", "title": "Calm end-of-day study", "message": "You will feel much more prepared tomorrow after a quick recap tonight."},
        {"id": "e23", "title": "Update your daily progress", "message": "Finish one short quiz or notes review in StudyGenie AI."},
        {"id": "e24", "title": "Read your summary sheet", "message": "A quiet 15-minute scan of your summary notes wraps up the day cleanly."},
        {"id": "e25", "title": "Prepare for a smooth tomorrow", "message": "Reviewing key points now gives you a head start in the morning."},
        {"id": "e26", "title": "Build lasting understanding", "message": "Revisiting difficult chapters calmly each evening brings real mastery."},
        {"id": "e27", "title": "6 PM recap time", "message": "Check today's key formulas, terms, and definitions one more time."},
        {"id": "e28", "title": "Take 20 minutes to revise", "message": "A short session now keeps tomorrow morning's plan light."},
        {"id": "e29", "title": "Nice work staying consistent", "message": "One final review seals today's study effort neatly."},
        {"id": "e30", "title": "Evening recap quiz", "message": "Reinforce today's lesson with a quick set of practice questions."},
        {"id": "e31", "title": "Quick takeaway review", "message": "Look over 5 key takeaways tonight to keep them fresh for tomorrow."},
        {"id": "e32", "title": "End the day strong", "message": "Open StudyGenie AI for one calm revision round before winding down."},
    ],
}

SLOT_CODE_TO_CATEGORY = {
    "06": "morning",
    "12": "afternoon",
    "15": "productivity",
    "18": "evening",
}


def total_slogan_count() -> int:
    return sum(len(items) for items in SLOGAN_BANK.values())


def pick_slogan(user_oid, slot_category: str, *, rng: random.Random | None = None) -> dict[str, str]:
    """Randomly pick a slogan for ``slot_category`` avoiding recently sent slogans for this user."""
    category = slot_category if slot_category in SLOGAN_BANK else "morning"
    pool = SLOGAN_BANK[category]
    chooser = rng or random.SystemRandom()

    recent_ids: set[str] = set()
    try:
        db = get_db()
        history = list(
            db.sloganhistory.find({"user": user_oid, "slot": category}, {"sloganId": 1, "sentAt": 1})
            .sort([("sentAt", -1)])
            .limit(max(1, len(pool) - 1))
        )
        recent_ids = {str(row.get("sloganId") or "") for row in history if row.get("sloganId")}
    except Exception:
        recent_ids = set()

    fresh_candidates = [item for item in pool if item["id"] not in recent_ids]
    chosen = chooser.choice(fresh_candidates if fresh_candidates else pool)

    try:
        db = get_db()
        db.sloganhistory.insert_one(
            {
                "user": user_oid,
                "slot": category,
                "sloganId": chosen["id"],
                "sentAt": utc_now(),
            }
        )
        # Keep history bounded cleanly per user/slot
        if len(recent_ids) >= len(pool) - 1:
            cutoff_rows = list(
                db.sloganhistory.find({"user": user_oid, "slot": category}, {"_id": 1})
                .sort([("sentAt", -1)])
                .limit(5)
            )
            keep_ids = [r["_id"] for r in cutoff_rows]
            if keep_ids:
                db.sloganhistory.delete_many({"user": user_oid, "slot": category, "_id": {"$nin": keep_ids}})
    except Exception:
        pass

    return {**chosen, "category": category}
