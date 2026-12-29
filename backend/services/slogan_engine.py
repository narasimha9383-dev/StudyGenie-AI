"""Dynamic time-based motivational slogan engine (128 unique slogans across 4 daily slots).

Slots:
- 06:00 ("06" / "morning"): Morning motivation (32 slogans)
- 12:00 ("12" / "afternoon"): Afternoon check-in (32 slogans)
- 18:00 ("18" / "evening"): Evening study & revision (32 slogans)
- 22:00 ("22" / "night"): Calm night recap & appreciation (32 slogans)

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
    "night": [
        {"id": "n01", "title": "10 PM calm wrap-up", "message": "Take 5 peaceful minutes to glance at what you learned today before sleeping well."},
        {"id": "n02", "title": "Proud of your effort today", "message": "Even small progress counts. Close today gently with a quick summary glance."},
        {"id": "n03", "title": "Night recap reminder", "message": "A relaxed look at 5 flashcards right now helps your brain lock them in overnight."},
        {"id": "n04", "title": "Good night check-in", "message": "Think of one concept that clicked today, then give yourself permission to rest."},
        {"id": "n05", "title": "Quiet 10 PM reflection", "message": "Preview tomorrow's study plan for one minute so you wake up feeling calm and clear."},
        {"id": "n06", "title": "End your day feeling good", "message": "You showed up for your studies today. Skim today's notes once and unwind."},
        {"id": "n07", "title": "Sleep strengthens memory", "message": "Reviewing key points lightly before sleep helps tomorrow's recall feel effortless."},
        {"id": "n08", "title": "Light night review", "message": "No heavy studying needed at 10 PM—just a gentle 5-minute recap before bed."},
        {"id": "n09", "title": "Set up a peaceful tomorrow", "message": "Choose your top morning topic now so tomorrow starts smoothly without stress."},
        {"id": "n10", "title": "Celebrate today's win", "message": "Every page you read brings you closer. Take a calm peek at your progress."},
        {"id": "n11", "title": "Gentle 10 PM reminder", "message": "Save one quick question for tomorrow's AI Tutor session and rest easy tonight."},
        {"id": "n12", "title": "Soft wind-down recap", "message": "Review three key definitions tonight, then put your phone down and sleep well."},
        {"id": "n13", "title": "You kept going today", "message": "Consistency feels good. Check off any finished task in your Study Planner."},
        {"id": "n14", "title": "Five-minute memory check", "message": "Flip through 5 due flashcards calmly before calling it a night."},
        {"id": "n15", "title": "Tomorrow is already lighter", "message": "Every short evening review takes pressure off exam week."},
        {"id": "n16", "title": "Calm evening finish", "message": "Read one summary paragraph from your latest notes and enjoy a restful night."},
        {"id": "n17", "title": "Nighttime study appreciation", "message": "Steady effort beats cramming every time. You are building a strong habit."},
        {"id": "n18", "title": "Prepare calmly for 6 AM", "message": "A quick look at tomorrow's first task keeps your morning simple and focused."},
        {"id": "n19", "title": "Slow and steady wins", "message": "Whether you studied 2 hours or 15 minutes today, progress is progress."},
        {"id": "n20", "title": "Rest your mind tonight", "message": "Do one light recap of today's key formula or term, then get good sleep."},
        {"id": "n21", "title": "10 PM progress check", "message": "Open your workspace to see what you accomplished today before resting."},
        {"id": "n22", "title": "End the day with clarity", "message": "Jot down your main takeaway for today and sleep peacefully."},
        {"id": "n23", "title": "Friendly night note", "message": "Nice work today. Your notes and flashcards will be right here in the morning."},
        {"id": "n24", "title": "Keep tomorrow stress-free", "message": "A 2-minute glance at tomorrow's Study Planner gives you a calm head start."},
        {"id": "n25", "title": "Peaceful revision wrap", "message": "Revisit one favorite concept from today so it stays fresh overnight."},
        {"id": "n26", "title": "Well done showing up", "message": "Learning is a marathon, not a sprint. Give yourself credit and rest well."},
        {"id": "n27", "title": "Quick bedtime takeaways", "message": "Skim 5 key bullet points from your StudyGenie notes and wind down."},
        {"id": "n28", "title": "Your streak is growing", "message": "Each calm daily check-in adds up to real exam confidence."},
        {"id": "n29", "title": "Clear mind before sleep", "message": "Mark completed items done and let tomorrow wait until morning."},
        {"id": "n30", "title": "Easy night review", "message": "Glance at one saved card or summary note, then enjoy a good night's sleep."},
        {"id": "n31", "title": "Tomorrow starts rested", "message": "Great memory needs great sleep. Wrap up gently and recharge tonight."},
        {"id": "n32", "title": "Good night, study buddy", "message": "You did enough for today. Rest well and we will pick up smoothly at 6 AM."},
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
    "18": "evening",
    "22": "night",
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
