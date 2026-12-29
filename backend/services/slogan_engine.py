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
        {"id": "m01", "title": "Hey buddy! Wake up! 📚", "message": "It's study time now. Play tomorrow, build your future today!"},
        {"id": "m02", "title": "Rise and grind, future topper! ☀️", "message": "Fresh brain = fast learning. Knock out your toughest topic first!"},
        {"id": "m03", "title": "HEY BUDDY! Future calling! 📞", "message": "Your dream career doesn't hit snooze. Open your notes and begin!"},
        {"id": "m04", "title": "Snooze button = trap! ⏰", "message": "One focused hour right now beats four distracted hours tonight."},
        {"id": "m05", "title": "Good morning, legend! 🚀", "message": "Coffee or water ready? Let's crush one chapter before breakfast!"},
        {"id": "m06", "title": "Early bird wins the exam! 🐦", "message": "While others are dreaming, you're preparing. Let's go, buddy!"},
        {"id": "m07", "title": "Your brain is at 100% battery! 🔋", "message": "Don't waste peak energy on reels. Feed it something that pays off!"},
        {"id": "m08", "title": "Quick wake-up challenge! 💪", "message": "Study just 25 minutes right now — bet you won't want to stop!"},
        {"id": "m09", "title": "New day, clean slate! ✨", "message": "Yesterday doesn't matter. Today's study session builds tomorrow's score."},
        {"id": "m10", "title": "Psst... your textbook missed you! 😅", "message": "Stop staring at the ceiling and give your PDF 30 honest minutes!"},
        {"id": "m11", "title": "Champions start early! 🏆", "message": "A quiet morning + focused notes = unstoppable exam confidence."},
        {"id": "m12", "title": "Future you says thank you! 🙏", "message": "Every page you read this morning saves stress before exam week."},
        {"id": "m13", "title": "No excuses this morning! ⚡", "message": "Small daily progress creates massive results. Open StudyGenie now!"},
        {"id": "m14", "title": "Morning mission unlocked! 🎯", "message": "Pick 1 weak topic, review the notes, and win the first hour!"},
        {"id": "m15", "title": "Phone down, books up! 📖", "message": "Instagram memes will still be there at night. Your exam date won't wait!"},
        {"id": "m16", "title": "Let's protect that streak! 🔥", "message": "Show up for yourself today. Consistency beats talent every time."},
        {"id": "m17", "title": "Plot twist: you actually love studying! 😉", "message": "Especially once concepts click. Try 10 flashcards right now!"},
        {"id": "m18", "title": "6 AM club, roll call! 🙋", "message": "Present and ready to learn? Tap here and start your focus timer!"},
        {"id": "m19", "title": "Beat yesterday's you! 📈", "message": "You don't have to study everything — just more clearly than yesterday."},
        {"id": "m20", "title": "Success starts before noon! 🌅", "message": "Finish your hardest lesson early and enjoy the rest of your day guilt-free!"},
        {"id": "m21", "title": "Scroll later, succeed now! 💡", "message": "Your morning mood sets your whole day. Start sharp with StudyGenie AI."},
        {"id": "m22", "title": "Hey genius, lights on! 🧠", "message": "Those formulas won't memorize themselves. Let's review them fresh!"},
        {"id": "m23", "title": "Dream big, revise early! 🌟", "message": "High marks are built in quiet mornings nobody else sees."},
        {"id": "m24", "title": "Mini quiz to wake up? 🎓", "message": "Test 5 questions right now and jumpstart your brain faster than caffeine!"},
        {"id": "m25", "title": "Your future self is watching! 👀", "message": "Make them proud with one focused morning study block."},
        {"id": "m26", "title": "Discipline tastes better than regret! 💯", "message": "Open your study plan and tick off your first task today."},
        {"id": "m27", "title": "Hey buddy! Time to shine! ✨", "message": "You've got the tools and the notes. All that's left is starting!"},
        {"id": "m28", "title": "Outwork your distractions! 🛡️", "message": "Mute notifications for 45 minutes and watch how fast you learn."},
        {"id": "m29", "title": "Brain gym is officially open! 🏋️", "message": "First rep of the day: read your summary notes once through."},
        {"id": "m30", "title": "Big goals need early starts! 🧭", "message": "Please come and study for your future — one step at a time!"},
        {"id": "m31", "title": "Zero panic exam plan starts now! ✅", "message": "Starting early is the ultimate exam cheat code. Let's revise!"},
        {"id": "m32", "title": "Rise up, study buddy! 📚", "message": "One strong morning session puts you ahead of 90% of the crowd."},
    ],
    "afternoon": [
        {"id": "a01", "title": "Buddy, where are you? 👀", "message": "Stop scrolling! Your books are waiting. Let's study!"},
        {"id": "a02", "title": "Half the day is gone! ⏳", "message": "Quick check-in: did you finish today's top topic yet? Let's do it now!"},
        {"id": "a03", "title": "Caught you scrolling! 😆", "message": "YouTube & reels can wait. Give StudyGenie 20 minutes first!"},
        {"id": "a04", "title": "Lunch break over, study mode ON! 🍛➡️📚", "message": "Energy refueled! Turn those calories into exam marks."},
        {"id": "a05", "title": "Don't let the day slip away! 🎯", "message": "One focused afternoon session can rescue your entire schedule."},
        {"id": "a06", "title": "Hey buddy! Quick reality check! ⏰", "message": "Exams don't pause while we watch 'just one more video.' Come study!"},
        {"id": "a07", "title": "Midday momentum boost! ⚡", "message": "Open your notes, read 2 key sections, and feel instantly unstoppable!"},
        {"id": "a08", "title": "Your future self needs you! 💼", "message": "Every concept mastered today is one less headache before placements."},
        {"id": "a09", "title": "Friendly nudge from StudyGenie! 👋", "message": "Missing you on the leaderboard! Knock out a quiz and climb up!"},
        {"id": "a10", "title": "Plot twist: break is over! 😄", "message": "Hope you rested well! Now let's crush 10 flashcards in 5 minutes."},
        {"id": "a11", "title": "No afternoon slump allowed! 🔥", "message": "Grab some water, sit up straight, and tackle your next planned task!"},
        {"id": "a12", "title": "Your PDF is getting lonely! 🥺", "message": "You uploaded it to learn it. Come read the summary together!"},
        {"id": "a13", "title": "12 PM checkpoint! ✅", "message": "Even a short 30-minute revision now keeps your momentum alive."},
        {"id": "a14", "title": "Build skills, not watch history! 📱❌", "message": "Algorithms love your time. Invest it in your own future instead!"},
        {"id": "a15", "title": "Hey topper, still awake? ☕", "message": "One quick topic before you relax makes your afternoon a total win."},
        {"id": "a16", "title": "Study now, chill guilt-free later! 😎", "message": "You'll enjoy the evening 10x more once your tasks are green."},
        {"id": "a17", "title": "Challenge: beat your last quiz score! 🎮", "message": "Can you score higher than last time? Jump into Quiz Generator now!"},
        {"id": "a18", "title": "Discipline check-in! 💯", "message": "Motivation fades; habits stay. Show up right now for 25 minutes."},
        {"id": "a19", "title": "Wait — did you forget me? 😢", "message": "Your AI Study Buddy is ready with notes, quizzes, and answers. Come back!"},
        {"id": "a20", "title": "Stay hungry for progress! 🚀", "message": "A few focused questions right now could be the exact ones in your exam."},
        {"id": "a21", "title": "Tiny steps = huge grades! 📊", "message": "Don't aim for perfection. Just open one chapter and read one page."},
        {"id": "a22", "title": "Noon reset, buddy! 🔄", "message": "Slow morning? Doesn't matter. Your comeback starts right this second!"},
        {"id": "a23", "title": "Less wishing, more revising! ✍️", "message": "Turn 'I should study' into 'Done!' with one short focus timer."},
        {"id": "a24", "title": "Your classmates are locking in! 👀", "message": "Keep pace with the leaderboard — finish one study block now!"},
        {"id": "a25", "title": "Brain snack time! 🧠", "message": "Skip the endless scroll and review 5 quick flashcards instead."},
        {"id": "a26", "title": "Future paycheck reminder! 💰", "message": "Skills pay the bills. Invest 30 minutes into your studies today!"},
        {"id": "a27", "title": "Hey buddy! Eyes on the prize! 🏁", "message": "The syllabus won't finish itself — let's knock out one more unit."},
        {"id": "a28", "title": "Active recall beats re-reading! 🎯", "message": "Ask your AI Tutor one tough question right now and lock it in."},
        {"id": "a29", "title": "Don't ghost your goals! 👻", "message": "Answer this call, open StudyGenie, and crush one quick session!"},
        {"id": "a30", "title": "Afternoon power move! ⚡", "message": "Start a 25-minute Pomodoro timer and watch distractions disappear."},
        {"id": "a31", "title": "You're closer than you think! 🌟", "message": "Every midday revision cements concepts in long-term memory."},
        {"id": "a32", "title": "Hey buddy! Come study! 📚", "message": "Play later, build your future right now. You've got this!"},
    ],
    "productivity": [
        {"id": "p01", "title": "Hey champion! 🏆", "message": "Don't waste your afternoon. Your competitors are preparing!"},
        {"id": "p02", "title": "3 PM focus sprint! ⏱️", "message": "Beat the sleepy hour with a fast 25-minute active-recall session!"},
        {"id": "p03", "title": "Sleepy eyes? Splash water & lock in! 💧", "message": "Champions push through the 3 PM dip. Let's crack 1 topic!"},
        {"id": "p04", "title": "Deep work hour starts now! 🧠", "message": "Close extra tabs, mute reels, and focus solely on your exam goals."},
        {"id": "p05", "title": "Your future self wants a raise! 💼", "message": "Afternoon effort builds the knowledge that separates you from the rest."},
        {"id": "p06", "title": "Power hour challenge! ⚡", "message": "Read 1 topic + take 1 mini quiz before 4 PM. Are you in?"},
        {"id": "p07", "title": "Tick-tock, exam clock! ⏰", "message": "One productive hour at 3 PM saves a panicked all-nighter later."},
        {"id": "p08", "title": "Swap scrolling for scoring! 📈", "message": "Every minute spent practicing MCQs pays back in real marks."},
        {"id": "p09", "title": "Out-focus the distraction trap! 🛡️", "message": "Put your phone on DND for 30 mins after tapping into StudyGenie!"},
        {"id": "p10", "title": "Boss level unlocked! 🎮", "message": "Tackle that one tricky concept you've been avoiding all week."},
        {"id": "p11", "title": "Hey buddy, don't nap on your dreams! 😴❌", "message": "A 5-minute walk + 30 minutes of notes beats a 2-hour unplanned nap!"},
        {"id": "p12", "title": "Consistent > Lucky! 🔥", "message": "Luck helps once. Daily 3 PM focus wins every single semester."},
        {"id": "p13", "title": "Speed round: 10 flashcards! ⚡", "message": "Takes 3 minutes, keeps your memory razor sharp! Ready?"},
        {"id": "p14", "title": "Ask the AI Tutor that doubt! 🤖", "message": "Don't carry confusion into the exam hall — clear it in 60 seconds!"},
        {"id": "p15", "title": "Pro tip: teach it back! 🗣️", "message": "Summarize one section in your own words to remember it 2x longer."},
        {"id": "p16", "title": "Mid-afternoon wake-up call! 🔔", "message": "Still time to make today your most productive day this week!"},
        {"id": "p17", "title": "Weak topics hate this trick! 😏", "message": "Check your Study Planner — it already queued your lowest-scoring topic."},
        {"id": "p18", "title": "Momentum check! 🚀", "message": "Keep stacking small wins today. Future you will celebrate!"},
        {"id": "p19", "title": "One chapter closer to freedom! 🎓", "message": "Imagine finishing syllabus early with zero stress. Start now!"},
        {"id": "p20", "title": "Focus like it's exam eve! 📝", "message": "Except without the panic. That's the power of studying at 3 PM."},
        {"id": "p21", "title": "Zero regrets by tonight! ✅", "message": "Put in 45 honest minutes right now and own the rest of your day."},
        {"id": "p22", "title": "Don't let comfort steal your goal! 🏆", "message": "Hard work right now makes tomorrow's exams feel easy."},
        {"id": "p23", "title": "Brain fuel needed! ⚙️", "message": "Drink water, stretch your shoulders, and open your Quiz Generator!"},
        {"id": "p24", "title": "Be the friend who's prepared! 😎", "message": "Everyone else asks for notes the night before. Be the one who knows them."},
        {"id": "p25", "title": "3 PM = Upgrade hour! 💎", "message": "Learn one high-yield definition or formula right now."},
        {"id": "p26", "title": "Excuse detector triggered! 🚨", "message": "No 'I'll do it at 5.' You know how that ends! Open it now!"},
        {"id": "p27", "title": "Sharp minds practice daily! ✨", "message": "Turn your afternoon into real progress with one focused task."},
        {"id": "p28", "title": "Stay ahead of the curve! 📊", "message": "Even 20 minutes of spaced revision boosts exam recall massively."},
        {"id": "p29", "title": "Don't break the chain! 🔗", "message": "Every completed task adds to your streak and Community rank."},
        {"id": "p30", "title": "Results love discipline! 💪", "message": "Stop waiting for the 'perfect mood' — start and the mood follows!"},
        {"id": "p31", "title": "Your study buddy is cheering! 🎉", "message": "Let's knock out this afternoon session and hit your daily target!"},
        {"id": "p32", "title": "Focus mode: ENGAGED! 🔥", "message": "Lock in for 25 minutes. Watch how proud you feel after!"},
    ],
    "evening": [
        {"id": "e01", "title": "Buddy, it's revision time! 🔥", "message": "One more study session today can make a difference tomorrow!"},
        {"id": "e02", "title": "Golden hour for revision! 🌇", "message": "Revise what you learned earlier so your brain locks it in overnight."},
        {"id": "e03", "title": "HEY BUDDY! Final push! 📚", "message": "Please come and study for your future — finish today strong!"},
        {"id": "e04", "title": "Day's not over yet, champ! 🏆", "message": "One quick evening quiz turns today's effort into permanent memory."},
        {"id": "e05", "title": "Sleep locks in what you revise! 🧠💤", "message": "Spend 20 minutes reviewing key concepts before winding down tonight."},
        {"id": "e06", "title": "Check your streak! 🔥", "message": "Don't let today end with zero progress. Complete 1 quick session!"},
        {"id": "e07", "title": "Evening reality check! 👀", "message": "Did you conquer your weak topic today? Never too late — start now!"},
        {"id": "e08", "title": "End the day like a winner! ✨", "message": "A calm 30-minute revision beats going to bed wishing you had studied."},
        {"id": "e09", "title": "YouTube can wait till 9 PM! 😅", "message": "Finish your revision checklist first, then relax 100% guilt-free!"},
        {"id": "e10", "title": "Future topper wrap-up! 🎓", "message": "Review your generated notes & test yourself on 5 flashcards now."},
        {"id": "e11", "title": "Consistency makes legends! 💪", "message": "Showing up in the evening proves you're serious about your goals."},
        {"id": "e12", "title": "6 PM study bell! 🔔", "message": "Refresh your mind, grab tea/water, and lock in for one solid round!"},
        {"id": "e13", "title": "Revision = Retention! 📌", "message": "Without evening revision, we forget up to 70%. Keep it fresh right now!"},
        {"id": "e14", "title": "Check tomorrow's plan too! 🗓️", "message": "Revise today's notes and let StudyGenie AI plan tomorrow for you."},
        {"id": "e15", "title": "One last win before dinner! 🍽️", "message": "Complete just 1 planner task and earn your evening chill!"},
        {"id": "e16", "title": "Your dreams called again! 📞", "message": "They asked if you revised today. Tell them yes by opening StudyGenie!"},
        {"id": "e17", "title": "Close the gaps tonight! 🎯", "message": "Missed questions earlier? Re-attempt that quiz and hit 80%+!"},
        {"id": "e18", "title": "Don't leave doubts for exam day! 🤖", "message": "Ask your AI Tutor to explain any confusing topic simply right now."},
        {"id": "e19", "title": "Slow progress is still progress! 🌱", "message": "Even 15 focused minutes this evening beats zero. Let's do it!"},
        {"id": "e20", "title": "Evening flashcards sprint! ⚡", "message": "Flip through your due cards and mark the tricky ones for repeat practice."},
        {"id": "e21", "title": "Make today count! 💯", "message": "Every evening session compounds into massive confidence before exams."},
        {"id": "e22", "title": "Pride > Regret tonight! 🌟", "message": "You'll sleep so much better knowing you kept your promise to yourself."},
        {"id": "e23", "title": "Keep the leaderboard hot! 📈", "message": "Climb a rank tonight with one quick quiz or notes review."},
        {"id": "e24", "title": "Brain review session live! 🎬", "message": "Press play on your revision notes instead of random autoplay videos."},
        {"id": "e25", "title": "Small effort, huge tomorrow! 🚀", "message": "30 minutes now means starting tomorrow ahead of schedule."},
        {"id": "e26", "title": "Psst... future engineer/pro! 💼", "message": "Hard chapters mastered in the evening build unstoppable expertise."},
        {"id": "e27", "title": "Revision check-in! ✅", "message": "Scan today's formulas, definitions, and key points one more time."},
        {"id": "e28", "title": "Beat procrastination tonight! 🥊", "message": "Stop pushing it to tomorrow morning. Take 20 minutes right now!"},
        {"id": "e29", "title": "You're doing amazing — keep going! 💚", "message": "One focused evening wrap-up seals today as a certified win."},
        {"id": "e30", "title": "Exam-ready energy! 🔥", "message": "Turn your notes into muscle memory with a quick recap quiz."},
        {"id": "e31", "title": "Almost bedtime? Quick recap first! 🌙", "message": "5 key takeaways now = sharper memory when you wake up!"},
        {"id": "e32", "title": "Finish strong, study buddy! 📚", "message": "Play tomorrow, build your future today. Open StudyGenie for 1 quick round!"},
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
