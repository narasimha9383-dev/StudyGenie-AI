import { useState } from "react";
import { motion } from "framer-motion";
import { ArrowLeft, CheckCircle2, Eye, EyeOff, KeyRound, LockKeyhole, Mail, Send } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import AuthLayout from "../layouts/AuthLayout";
import OtpVerificationCard from "../components/forms/OtpVerificationCard";
import api from "../api/axios";

export default function ForgotPassword() {
  const navigate = useNavigate();
  const [step, setStep] = useState("email"); // "email" | "otp" | "password" | "done"
  const [email, setEmail] = useState("");
  const [otpMeta, setOtpMeta] = useState({ expiresInSeconds: 300, resendCooldownSeconds: 60 });
  const [resetToken, setResetToken] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [show, setShow] = useState(false);
  const [loading, setLoading] = useState(false);
  const [resending, setResending] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  const requestOtp = async (event) => {
    event.preventDefault();
    setError("");
    setSuccess("");
    setLoading(true);
    try {
      const { data } = await api.post("/auth/forgot-password", { email });
      setEmail(data.email || email.trim().toLowerCase());
      setOtpMeta({
        expiresInSeconds: data.expiresInSeconds || 300,
        resendCooldownSeconds: data.resendCooldownSeconds || 60,
      });
      setStep("otp");
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not send reset code right now. Please try again.");
    } finally {
      setLoading(false);
    }
  };

  const verifyOtp = async (otpCode) => {
    setError("");
    setLoading(true);
    try {
      const { data } = await api.post("/auth/verify-reset-otp", { email, otp: otpCode });
      setResetToken(data.resetToken);
      setStep("password");
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Invalid or expired reset code.");
    } finally {
      setLoading(false);
    }
  };

  const resendOtp = async () => {
    setResending(true);
    setError("");
    try {
      const { data } = await api.post("/auth/resend-otp", { email, purpose: "reset_password" });
      setSuccess("A fresh 6-digit reset code has been sent.");
      window.setTimeout(() => setSuccess(""), 4000);
      return {
        ok: true,
        expiresInSeconds: data.expiresInSeconds || 300,
        resendCooldownSeconds: data.resendCooldownSeconds || 60,
      };
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not resend reset code.");
      return { ok: false };
    } finally {
      setResending(false);
    }
  };

  const updatePassword = async (event) => {
    event.preventDefault();
    if (password.length < 8) return setError("Use at least 8 characters for your new password.");
    if (password !== confirm) return setError("Passwords do not match.");
    setError("");
    setLoading(true);
    try {
      await api.post("/auth/reset-password", { resetToken, password });
      setStep("done");
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not reset password. Please try again.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <AuthLayout>
      <motion.div initial={{ opacity: 0, x: 20 }} animate={{ opacity: 1, x: 0 }} className="auth-card p-6 sm:p-8">
        {step === "email" && (
          <>
            <Link to="/login" className="inline-flex items-center gap-2 text-sm text-zinc-400 transition hover:text-[#65ff45]">
              <ArrowLeft size={16} /> Back to sign in
            </Link>
            <div className="mt-8 grid h-12 w-12 place-items-center rounded-2xl border border-[#39ff14]/25 bg-[#39ff14]/10 text-[#65ff45]">
              <KeyRound size={22} />
            </div>
            <h1 className="mt-5 font-[Space_Grotesk] text-3xl font-bold">Reset your password</h1>
            <p className="mt-3 text-sm leading-6 text-zinc-400">
              Enter your registered email and we&apos;ll send a 6-digit password reset code valid for 5 minutes.
            </p>
            {error && <p role="alert" className="mt-5 rounded-xl border border-red-400/30 bg-red-500/10 p-3 text-sm text-red-200">{error}</p>}
            <form onSubmit={requestOtp} className="mt-7 space-y-4">
              <div className="auth-field">
                <Mail className="pointer-events-none absolute left-4 top-[18px] z-10 text-zinc-500" size={18} />
                <input id="forgot-email" type="email" placeholder=" " value={email} onChange={(event) => setEmail(event.target.value)} required />
                <label htmlFor="forgot-email">Email address</label>
              </div>
              <button disabled={loading} className="auth-primary w-full disabled:bg-zinc-700 disabled:text-zinc-400">
                {loading ? "Sending reset code…" : <>Send reset code <Send size={17} /></>}
              </button>
            </form>
          </>
        )}

        {step === "otp" && (
          <OtpVerificationCard
            email={email}
            title="Enter reset code"
            subtitle="If an account exists, we sent a 6-digit reset code to"
            submitLabel="Verify reset code"
            expiresInSeconds={otpMeta.expiresInSeconds}
            resendCooldownSeconds={otpMeta.resendCooldownSeconds}
            loading={loading}
            resending={resending}
            error={error}
            success={success}
            onVerify={verifyOtp}
            onResend={resendOtp}
            onBack={() => { setStep("email"); setError(""); setSuccess(""); }}
          />
        )}

        {step === "password" && (
          <>
            <div className="grid h-12 w-12 place-items-center rounded-2xl border border-[#39ff14]/25 bg-[#39ff14]/10 text-[#65ff45]">
              <LockKeyhole size={22} />
            </div>
            <h1 className="mt-5 font-[Space_Grotesk] text-3xl font-bold">Choose a new password</h1>
            <p className="mt-3 text-sm leading-6 text-zinc-400">Previous reset tokens and active sessions will be invalidated automatically.</p>
            {error && <p role="alert" className="mt-5 rounded-xl border border-red-400/30 bg-red-500/10 p-3 text-sm text-red-200">{error}</p>}
            <form onSubmit={updatePassword} className="mt-7 space-y-4">
              <div className="auth-field">
                <LockKeyhole className="pointer-events-none absolute left-4 top-[18px] z-10 text-zinc-500" size={18} />
                <input id="reset-new-password" type={show ? "text" : "password"} placeholder=" " value={password} onChange={(event) => setPassword(event.target.value)} minLength="8" required />
                <label htmlFor="reset-new-password">New password</label>
                <button type="button" onClick={() => setShow(!show)} className="absolute right-4 top-[17px] text-zinc-500 hover:text-[#65ff45]" aria-label={show ? "Hide password" : "Show password"}>
                  {show ? <EyeOff size={18} /> : <Eye size={18} />}
                </button>
              </div>
              <div className="auth-field">
                <LockKeyhole className="pointer-events-none absolute left-4 top-[18px] z-10 text-zinc-500" size={18} />
                <input id="reset-confirm-password" type={show ? "text" : "password"} placeholder=" " value={confirm} onChange={(event) => setConfirm(event.target.value)} required />
                <label htmlFor="reset-confirm-password">Confirm new password</label>
              </div>
              <button disabled={loading} className="auth-primary w-full disabled:bg-zinc-700 disabled:text-zinc-400">
                {loading ? "Updating password…" : "Update password"}
              </button>
            </form>
          </>
        )}

        {step === "done" && (
          <div className="py-10 text-center">
            <span className="mx-auto grid h-16 w-16 place-items-center rounded-full bg-[#39ff14]/15 text-[#65ff45]">
              <CheckCircle2 size={32} />
            </span>
            <h1 className="mt-6 font-[Space_Grotesk] text-3xl font-bold">Password updated</h1>
            <p className="mt-3 text-sm leading-6 text-zinc-400">Your account is secured with your new password. Sign in with a fresh verification code.</p>
            <button onClick={() => navigate("/login")} className="auth-primary mt-7 w-full">Back to sign in</button>
          </div>
        )}
      </motion.div>
    </AuthLayout>
  );
}
