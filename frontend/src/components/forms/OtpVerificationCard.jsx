import { useEffect, useRef, useState } from "react";
import { ArrowLeft, CheckCircle2, RefreshCw, ShieldCheck } from "lucide-react";

const formatClock = (seconds) => {
  const safe = Math.max(0, seconds);
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
};

export default function OtpVerificationCard({
  email,
  title = "Verify your email",
  subtitle = "Enter the 6-digit verification code we sent to your inbox.",
  submitLabel = "Verify code",
  expiresInSeconds = 300,
  resendCooldownSeconds = 60,
  loading = false,
  resending = false,
  error = "",
  success = "",
  onVerify,
  onResend,
  onBack,
}) {
  const [digits, setDigits] = useState(["", "", "", "", "", ""]);
  const [expiryLeft, setExpiryLeft] = useState(expiresInSeconds);
  const [cooldownLeft, setCooldownLeft] = useState(resendCooldownSeconds);
  const inputRefs = useRef([]);

  useEffect(() => {
    setExpiryLeft(expiresInSeconds);
  }, [expiresInSeconds]);

  useEffect(() => {
    setCooldownLeft(resendCooldownSeconds);
  }, [resendCooldownSeconds]);

  useEffect(() => {
    inputRefs.current[0]?.focus();
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setExpiryLeft((v) => Math.max(0, v - 1));
      setCooldownLeft((v) => Math.max(0, v - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, []);

  const code = digits.join("");

  const handleChange = (index, rawValue) => {
    const cleaned = rawValue.replace(/\D/g, "");
    if (!cleaned) {
      setDigits((prev) => {
        const next = [...prev];
        next[index] = "";
        return next;
      });
      return;
    }

    if (cleaned.length > 1) {
      const sliced = cleaned.slice(0, 6).split("");
      const next = ["", "", "", "", "", ""];
      sliced.forEach((ch, idx) => {
        next[idx] = ch;
      });
      setDigits(next);
      inputRefs.current[Math.min(sliced.length, 5)]?.focus();
      return;
    }

    setDigits((prev) => {
      const next = [...prev];
      next[index] = cleaned;
      return next;
    });
    if (index < 5) inputRefs.current[index + 1]?.focus();
  };

  const handleKeyDown = (index, event) => {
    if (event.key === "Backspace" && !digits[index] && index > 0) {
      inputRefs.current[index - 1]?.focus();
    }
    if (event.key === "ArrowLeft" && index > 0) {
      inputRefs.current[index - 1]?.focus();
    }
    if (event.key === "ArrowRight" && index < 5) {
      inputRefs.current[index + 1]?.focus();
    }
  };

  const handlePaste = (event) => {
    const pasted = (event.clipboardData?.getData("text") || "").replace(/\D/g, "").slice(0, 6);
    if (!pasted) return;
    event.preventDefault();
    const next = ["", "", "", "", "", ""];
    pasted.split("").forEach((ch, idx) => {
      next[idx] = ch;
    });
    setDigits(next);
    inputRefs.current[Math.min(pasted.length - 1, 5)]?.focus();
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    if (code.length !== 6 || loading) return;
    onVerify(code);
  };

  const handleResend = async () => {
    if (cooldownLeft > 0 || resending || !onResend) return;
    const result = await onResend();
    if (result?.ok) {
      setDigits(["", "", "", "", "", ""]);
      setExpiryLeft(result.expiresInSeconds || 300);
      setCooldownLeft(result.resendCooldownSeconds || 60);
      inputRefs.current[0]?.focus();
    }
  };

  return (
    <div>
      {onBack && (
        <button
          type="button"
          onClick={onBack}
          className="inline-flex items-center gap-2 text-sm text-zinc-400 transition hover:text-[#65ff45]"
        >
          <ArrowLeft size={16} /> Back
        </button>
      )}

      <div className="mt-5 grid h-12 w-12 place-items-center rounded-2xl border border-[#39ff14]/30 bg-[#39ff14]/10 text-[#65ff45]">
        <ShieldCheck size={24} />
      </div>

      <h1 className="mt-5 font-[Space_Grotesk] text-3xl font-bold text-white">{title}</h1>
      <p className="mt-2.5 text-sm leading-6 text-zinc-400">
        {subtitle} <span className="font-medium text-zinc-200">{email}</span>
      </p>

      {error && (
        <p role="alert" className="mt-5 rounded-xl border border-red-400/30 bg-red-500/10 p-3 text-sm text-red-200">
          {error}
        </p>
      )}
      {success && (
        <p role="status" className="mt-5 flex items-center gap-2 rounded-xl border border-[#39ff14]/25 bg-[#39ff14]/10 p-3 text-sm text-[#65ff45]">
          <CheckCircle2 size={17} /> {success}
        </p>
      )}

      <form onSubmit={handleSubmit} className="mt-6 space-y-5">
        <div className="flex justify-between gap-2 sm:gap-3" onPaste={handlePaste}>
          {digits.map((digit, index) => (
            <input
              key={index}
              ref={(el) => { inputRefs.current[index] = el; }}
              type="text"
              inputMode="numeric"
              autoComplete={index === 0 ? "one-time-code" : "off"}
              maxLength={6}
              value={digit}
              onChange={(event) => handleChange(index, event.target.value)}
              onKeyDown={(event) => handleKeyDown(index, event)}
              aria-label={`Verification digit ${index + 1}`}
              className="h-14 w-11 rounded-xl border border-white/15 bg-[#101513] text-center font-mono text-2xl font-bold text-white outline-none transition focus:border-[#39ff14] focus:shadow-[0_0_16px_rgba(57,255,20,0.2)] sm:w-14"
            />
          ))}
        </div>

        <div className="flex items-center justify-between text-xs text-zinc-400">
          <span>
            {expiryLeft > 0 ? (
              <>Expires in <b className="font-mono text-[#65ff45]">{formatClock(expiryLeft)}</b></>
            ) : (
              <span className="text-red-300">Code expired — request a new one</span>
            )}
          </span>
          <span className="text-zinc-500">Max 5 attempts</span>
        </div>

        <button
          type="submit"
          disabled={loading || code.length !== 6 || Boolean(success)}
          className="auth-primary w-full disabled:bg-zinc-700 disabled:text-zinc-400"
        >
          {loading ? <span className="animate-pulse">Verifying…</span> : submitLabel}
        </button>
      </form>

      {onResend && (
        <div className="mt-5 flex items-center justify-between rounded-xl border border-white/10 bg-white/[.02] px-4 py-3 text-sm">
          <span className="text-zinc-400">Didn&apos;t receive the code?</span>
          <button
            type="button"
            disabled={cooldownLeft > 0 || resending}
            onClick={handleResend}
            className="inline-flex items-center gap-1.5 font-semibold text-[#65ff45] transition hover:text-white disabled:cursor-not-allowed disabled:text-zinc-500"
          >
            <RefreshCw size={14} className={resending ? "animate-spin" : ""} />
            {resending
              ? "Sending…"
              : cooldownLeft > 0
                ? `Resend in ${cooldownLeft}s`
                : "Resend code"}
          </button>
        </div>
      )}

      <p className="mt-4 text-center text-xs text-zinc-500">
        Check your spam/promotions folder if the email doesn&apos;t arrive within a minute. Never share your OTP code.
      </p>
    </div>
  );
}
