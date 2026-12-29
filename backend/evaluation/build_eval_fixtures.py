"""Generate realistic academic PDF fixtures for StudyGenie-AI RAG evaluation.

Creates:
- os_scheduling.pdf: 5-page OS lecture notes with running headers/footers,
  hyphenated line wraps, formulas, tables, lists, and multi-concept sections
  (FCFS, SJF, Priority, Round Robin, Deadlocks).
- dbms_networks.pdf: 4-page DBMS + Computer Networks notes with tables,
  running headers/footers, 1NF/2NF/3NF/BCNF, ACID, TCP/UDP, OSI model.
- scanned_blank.pdf: 3-page image-only PDF (no extractable text) for OCR detection.
- corrupted_stub.pdf: Invalid non-PDF bytes for corrupted-file rejection.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _header_footer(title: str, total_pages: int):
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawString(0.75 * inch, 10.55 * inch, title)
        canvas.drawRightString(7.75 * inch, 10.55 * inch, "Academic Reference Edition")
        canvas.drawString(0.75 * inch, 0.45 * inch, "Confidential Course Handout - Do Not Redistribute")
        canvas.drawRightString(7.75 * inch, 0.45 * inch, f"Page {doc.page} of {total_pages}")
        canvas.restoreState()

    return draw


def _styles():
    base = getSampleStyleSheet()
    h1 = ParagraphStyle("H1", parent=base["Heading1"], fontSize=16, spaceAfter=8, textColor=colors.HexColor("#111827"))
    h2 = ParagraphStyle("H2", parent=base["Heading2"], fontSize=12.5, spaceBefore=10, spaceAfter=4, textColor=colors.HexColor("#1f2937"))
    body = ParagraphStyle("Body", parent=base["BodyText"], fontSize=10.5, leading=14.5, spaceAfter=6)
    formula = ParagraphStyle("Formula", parent=base["BodyText"], fontSize=10.5, leading=14, leftIndent=18, fontName="Courier", spaceAfter=6)
    return h1, h2, body, formula


def _table_style():
    return TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ])


def build_os_scheduling(out_path: Path) -> None:
    h1, h2, body, formula = _styles()
    doc = SimpleDocTemplate(str(out_path), pagesize=letter, topMargin=0.9 * inch, bottomMargin=0.8 * inch)
    story = []

    # Page 1
    story.append(Paragraph("1. Operating Systems: CPU Process Scheduling", h1))
    story.append(Paragraph(
        "CPU scheduling is the fundamental operating system (OS) mechanism that selects which ready process "
        "in the ready queue receives the CPU next. The primary goals of CPU sched-uling are maximizing CPU "
        "utilization and throughput while minimizing waiting time, turnaround time, and response time. Scheduling "
        "decisions occur when a process switches from running to waiting, running to ready (pre-emptive), "
        "waiting to ready, or terminates.", body
    ))
    story.append(Paragraph("1.1 Key Performance Metrics and Formulas", h2))
    story.append(Paragraph(
        "Every scheduling algorithm is evaluated using exact timing definitions based on Arrival Time (AT), "
        "Burst Time (BT), and Completion Time (CT):", body
    ))
    story.append(Paragraph("Turnaround Time (TAT) = Completion Time (CT) - Arrival Time (AT)", formula))
    story.append(Paragraph("Waiting Time (WT) = Turnaround Time (TAT) - Burst Time (BT)", formula))
    story.append(Paragraph("Response Time (RT) = First CPU Allocation Time - Arrival Time (AT)", formula))
    story.append(Paragraph(
        "Non-preemptive scheduling allows a process to keep the CPU until it finishes its burst or blocks on I/O. "
        "Preemptive scheduling allows the OS scheduler to interrupt a running process when a higher-priority task "
        "arrives or when a fixed time quantum expires.", body
    ))
    story.append(PageBreak())

    # Page 2: FCFS
    story.append(Paragraph("2. First-Come First-Served (FCFS) Scheduling", h1))
    story.append(Paragraph(
        "First-Come First-Served (FCFS) is the simplest non-preemptive CPU scheduling algorithm. Processes are "
        "dispatched strictly in the order they arrive in the FIFO ready queue. Once a process receives the CPU, "
        "it runs to completion without interruption.", body
    ))
    story.append(Paragraph("2.1 Convoy Effect and Example", h2))
    story.append(Paragraph(
        "Consider three processes arriving at t=0: P1 (burst 24 ms), P2 (burst 3 ms), and P3 (burst 3 ms). "
        "Under FCFS, P1 executes from 0 to 24, P2 from 24 to 27, and P3 from 27 to 30. Their waiting times are "
        "0, 24, and 27 ms, giving an average waiting time of 17 ms. This slowdown of short jobs behind one long "
        "CPU-bound job is known as the convoy effect.", body
    ))
    story.append(Paragraph("2.2 Advantages and Disadvantages of FCFS", h2))
    story.append(Paragraph(
        "Advantages: FCFS is easy to understand and implement using a simple FIFO queue, has zero preemption "
        "overhead, and avoids starvation since every arriving process eventually executes. "
        "Disadvantages: Average waiting time is often very high, it suffers from the convoy effect, and it is "
        "poorly suited for interactive time-sharing systems because response time is unpredictable.", body
    ))
    story.append(PageBreak())

    # Page 3: SJF
    story.append(Paragraph("3. Shortest Job First (SJF) Scheduling", h1))
    story.append(Paragraph(
        "Shortest Job First (SJF) associates each process with the length of its next CPU burst and selects the "
        "process with the smallest burst time first. SJF is provably optimal because it produces the minimum "
        "possible average waiting time for a given set of processes.", body
    ))
    story.append(Paragraph("3.1 Preemptive Variant: Shortest Remaining Time First (SRTF)", h2))
    story.append(Paragraph(
        "The preemptive form of SJF is called Shortest Remaining Time First (SRTF). Whenever a new process arrives "
        "whose burst time is shorter than the remaining time of the currently executing process, SRTF preempts "
        "the running process and dispatches the shorter job immediately.", body
    ))
    story.append(Paragraph("3.2 Exponential Averaging and Limitations", h2))
    story.append(Paragraph(
        "Because exact future CPU burst lengths cannot be known in advance, the OS predicts them using "
        "exponential averaging of previous bursts:", body
    ))
    story.append(Paragraph("tau_(n+1) = alpha * t_n + (1 - alpha) * tau_n", formula))
    story.append(Paragraph(
        "Advantages: Minimum average waiting time and high throughput for short jobs. "
        "Disadvantages: True burst lengths are difficult to predict accurately, and long jobs can suffer from "
        "starvation when short jobs continuously arrive.", body
    ))
    story.append(PageBreak())

    # Page 4: Priority & Round Robin + Comparison Table
    story.append(Paragraph("4. Priority Scheduling and Round Robin (RR)", h1))
    story.append(Paragraph("4.1 Priority Scheduling", h2))
    story.append(Paragraph(
        "Priority scheduling assigns a numerical priority to each process and allocates the CPU to the highest "
        "priority ready process. It can be either preemptive or non-preemptive. A major drawback is indefinite "
        "blocking (starvation), where low-priority processes wait forever. The standard solution is aging, which "
        "gradually increases the priority of waiting processes over time.", body
    ))
    story.append(Paragraph("4.2 Round Robin (RR) Scheduling", h2))
    story.append(Paragraph(
        "Round Robin (RR) is a preemptive scheduling algorithm designed specifically for time-sharing interactive "
        "systems. Every process receives a fixed time slice called a time quantum (q), typically between 10 ms "
        "and 100 ms. If a process does not finish within q, it is preempted and placed at the tail of the circular "
        "ready queue. If q is too large, RR degenerates into FCFS; if q is too small, frequent context switching "
        "creates excessive overhead. RR prevents starvation and delivers fair, predictable response times.", body
    ))
    story.append(Paragraph("4.3 Comparison Table of CPU Scheduling Algorithms", h2))
    table_data = [
        ["Algorithm", "Preemptive", "Optimal Avg Wait", "Starvation Risk", "Best Use Case"],
        ["FCFS", "No", "No", "No", "Simple batch jobs"],
        ["SJF / SRTF", "Both", "Yes", "Yes (long jobs)", "Known short bursts"],
        ["Priority", "Both", "No", "Yes (low priority)", "Real-time critical tasks"],
        ["Round Robin (RR)", "Yes", "No", "No", "Interactive time-sharing"],
    ]
    tbl = Table(table_data, colWidths=[1.35 * inch, 0.9 * inch, 1.15 * inch, 1.2 * inch, 1.9 * inch])
    tbl.setStyle(_table_style())
    story.append(Spacer(1, 6))
    story.append(tbl)
    story.append(PageBreak())

    # Page 5: Deadlocks
    story.append(Paragraph("5. Deadlocks and Coffman Conditions", h1))
    story.append(Paragraph(
        "A deadlock occurs when a set of processes are permanently blocked because each process holds a resource "
        "and waits for another resource held by a different process in the set. A deadlock can arise if and only "
        "if all four Coffman conditions hold simultaneously:", body
    ))
    story.append(Paragraph("1. Mutual Exclusion: At least one resource must be held in a non-shareable mode.", body))
    story.append(Paragraph("2. Hold and Wait: A process holds at least one resource while waiting for additional resources.", body))
    story.append(Paragraph("3. No Preemption: Resources cannot be forcibly removed; they are released voluntarily.", body))
    story.append(Paragraph("4. Circular Wait: A closed cycle of processes exists where each waits for a resource held by the next.", body))
    story.append(Paragraph("5.1 Banker's Algorithm for Deadlock Avoidance", h2))
    story.append(Paragraph(
        "Dijkstra's Banker's Algorithm checks every resource allocation request before granting it to ensure the "
        "system remains in a safe state. A state is safe if there exists a safe sequence in which every process "
        "can obtain its maximum needed resources and complete without deadlock.", body
    ))

    cb = _header_footer("CS301 Operating Systems - Lecture Notes", 5)
    doc.build(story, onFirstPage=cb, onLaterPages=cb)


def build_dbms_networks(out_path: Path) -> None:
    h1, h2, body, formula = _styles()
    doc = SimpleDocTemplate(str(out_path), pagesize=letter, topMargin=0.9 * inch, bottomMargin=0.8 * inch)
    story = []

    # Page 1: Normalization
    story.append(Paragraph("1. Database Normalization", h1))
    story.append(Paragraph(
        "Normalization is the systematic process of decomposing relational database tables to eliminate data "
        "redundancy and avoid insertion, update, and deletion anomalies while preserving functional dependencies.", body
    ))
    story.append(Paragraph("1.1 Normal Forms: 1NF, 2NF, 3NF, and BCNF", h2))
    story.append(Paragraph(
        "First Normal Form (1NF) requires that every column contains only atomic, indivisible values with no "
        "repeating groups. Second Normal Form (2NF) requires 1NF plus the removal of partial dependencies so that "
        "every non-prime attribute depends on the entire candidate key.", body
    ))
    story.append(Paragraph(
        "Third Normal Form (3NF) requires 2NF and eliminates transitive dependencies between non-prime attributes. "
        "Boyce-Codd Normal Form (BCNF) is a stricter version of 3NF where for every non-trivial functional "
        "dependency X -> Y, the determinant X must be a superkey.", body
    ))
    story.append(PageBreak())

    # Page 2: ACID
    story.append(Paragraph("2. Transactions and ACID Properties", h1))
    story.append(Paragraph(
        "A database transaction is a logical unit of work that executes as an all-or-nothing operation. Relational "
        "database management systems guarantee reliability using the four ACID properties:", body
    ))
    acid_table = [
        ["Property", "Meaning", "Primary Mechanism"],
        ["Atomicity", "All operations commit or none take effect", "Undo log and rollback"],
        ["Consistency", "Database transitions between valid constraint states", "Integrity constraints & triggers"],
        ["Isolation", "Concurrent transactions execute without interference", "Locking / MVCC"],
        ["Durability", "Committed changes survive crashes and power loss", "Write-ahead logging (WAL)"],
    ]
    tbl = Table(acid_table, colWidths=[1.15 * inch, 3.05 * inch, 2.3 * inch])
    tbl.setStyle(_table_style())
    story.append(Spacer(1, 6))
    story.append(tbl)
    story.append(Spacer(1, 8))
    story.append(Paragraph(
        "Write-ahead logging (WAL) ensures durability by flushing log records to stable storage before modifying "
        "data pages on disk, enabling full crash recovery.", body
    ))
    story.append(PageBreak())

    # Page 3: TCP vs UDP
    story.append(Paragraph("3. Transport Layer: TCP vs UDP", h1))
    story.append(Paragraph(
        "The Transport Layer delivers end-to-end communication over IP networks using two primary protocols: "
        "Transmission Control Protocol (TCP) and User Datagram Protocol (UDP).", body
    ))
    story.append(Paragraph("3.1 TCP Three-Way Handshake", h2))
    story.append(Paragraph(
        "TCP establishes a reliable connection using a three-way handshake: (1) Client sends a SYN packet with "
        "an initial sequence number, (2) Server responds with SYN-ACK acknowledging the client sequence number, "
        "and (3) Client replies with ACK to finalize the established connection.", body
    ))
    net_table = [
        ["Feature", "TCP", "UDP"],
        ["Connection", "Connection-oriented (3-way handshake)", "Connectionless"],
        ["Reliability", "Reliable with ACK and retransmission", "Best-effort, no retransmission"],
        ["Ordering", "Guaranteed in-order byte stream", "No ordering guarantee"],
        ["Header Overhead", "20 bytes minimum", "8 bytes fixed"],
        ["Typical Uses", "HTTP/HTTPS, SSH, SMTP, FTP", "DNS, VoIP, video streaming, gaming"],
    ]
    ntbl = Table(net_table, colWidths=[1.35 * inch, 2.65 * inch, 2.5 * inch])
    ntbl.setStyle(_table_style())
    story.append(Spacer(1, 6))
    story.append(ntbl)
    story.append(PageBreak())

    # Page 4: OSI Model
    story.append(Paragraph("4. OSI Seven-Layer Reference Model", h1))
    story.append(Paragraph(
        "The OSI model divides network communication into seven layered abstractions from bottom to top: "
        "1. Physical (bits on media), 2. Data Link (frames and MAC addressing), 3. Network (packets and IP routing), "
        "4. Transport (segments, TCP/UDP, port numbers), 5. Session (dialog control), 6. Presentation (encoding, "
        "compression, encryption), and 7. Application (HTTP, DNS, SMTP user services).", body
    ))
    story.append(Paragraph(
        "Each layer communicates logically with its peer layer using encapsulation on the sender side and "
        "decapsulation on the receiver side.", body
    ))

    cb = _header_footer("CS302 DBMS & Computer Networks - Study Guide", 4)
    doc.build(story, onFirstPage=cb, onLaterPages=cb)


def build_scanned_blank(out_path: Path) -> None:
    """Create a 3-page image-only PDF simulating a scanned handout with zero embedded text."""
    imgs = []
    for idx in range(1, 4):
        img = Image.new("RGB", (612, 792), "white")
        draw = ImageDraw.Draw(img)
        draw.rectangle([50, 50, 562, 742], outline="black", width=2)
        draw.line([80, 120, 530, 120], fill="black", width=3)
        for y in range(170, 620, 35):
            draw.line([80, y, 510, y], fill="#334155", width=2)
        imgs.append(img)
    imgs[0].save(str(out_path), "PDF", save_all=True, append_images=imgs[1:], resolution=100.0)


def main() -> None:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    build_os_scheduling(FIXTURES_DIR / "os_scheduling.pdf")
    build_dbms_networks(FIXTURES_DIR / "dbms_networks.pdf")
    build_scanned_blank(FIXTURES_DIR / "scanned_blank.pdf")
    (FIXTURES_DIR / "corrupted_stub.pdf").write_bytes(b"NOT_A_REAL_PDF_CORRUPTED_BYTES\x00\x01\x02")
    print(f"Generated evaluation fixtures in {FIXTURES_DIR}")


if __name__ == "__main__":
    main()
