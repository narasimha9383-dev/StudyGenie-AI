import { useContext, useEffect, useState } from "react";
import { motion } from "framer-motion";
import { ArrowRight, CheckCircle2, Eye, EyeOff, LockKeyhole, Mail, Sparkles } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { AuthContext } from "../context/AuthContext";
import AuthLayout from "../layouts/AuthLayout";
import GoogleSignIn from "../components/forms/GoogleSignIn";
import OtpVerificationCard from "../components/forms/OtpVerificationCard";
import api from "../api/axios";

export default function Login() {
  const navigate = useNavigate();
  const { login } = useContext(AuthContext);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [remember, setRemember] = useState(true);
  const [loading, setLoading] = useState(false);
  const [resending, setResending] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [unverifiedEmail, setUnverifiedEmail] = useState("");
  const [otpStep, setOtpStep] = useState(null);

  useEffect(() => {
    const notice = sessionStorage.getItem("authNotice");
    if (notice) { setError(notice); sessionStorage.removeItem("authNotice"); }
  }, []);

  const finish = ({ user, token }) => {
    login(user, token, remember);
    setSuccess("Welcome back. Opening your learning workspace…");
    window.setTimeout(() => navigate("/dashboard"), 700);
  };

  const submit = async (event) => {
    event.preventDefault();
    setLoading(true);
    setError("");
    setSuccess("");
    setUnverifiedEmail("");
    try {
      const { data } = await api.post("/auth/login", { email, password });
      if (data.requiresOtp) {
        setOtpStep({
          email: data.email || email.trim().toLowerCase(),
          purpose: "login",
          expiresInSeconds: data.expiresInSeconds || 300,
          resendCooldownSeconds: data.resendCooldownSeconds || 60,
        });
      } else {
        finish(data);
      }
    } catch (requestError) {
      const status = requestError.response?.status;
      const code = requestError.response?.data?.code;
      const message = requestError.response?.data?.message;
      if (code === "email_not_verified") {
        setUnverifiedEmail(email.trim().toLowerCase());
      }
      setError(status >= 500 || requestError.code === "ERR_NETWORK" || requestError.code === "ECONNABORTED"
        ? message || "The server is unavailable. Please try again shortly."
        : message || "Sign-in failed. Please verify your details and try again.");
    } finally {
      setLoading(false);
    }
  };

  const startRegistrationVerify = async () => {
    if (!unverifiedEmail) return;
    setResending(true);
    setError("");
    try {
      const { data } = await api.post("/auth/resend-otp", { email: unverifiedEmail, purpose: "register" });
      setOtpStep({
        email: unverifiedEmail,
        purpose: "register",
        expiresInSeconds: data.expiresInSeconds || 300,
        resendCooldownSeconds: data.resendCooldownSeconds || 60,
      });
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not resend verification code.");
    } finally {
      setResending(false);
    }
  };

  const verifyOtp = async (otpCode) => {
    setLoading(true);
    setError("");
    try {
      const endpoint = otpStep.purpose === "register" ? "/auth/verify-registration-otp" : "/auth/verify-login-otp";
      const { data } = await api.post(endpoint, { email: otpStep.email, otp: otpCode });
      finish(data);
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Invalid or expired verification code.");
    } finally {
      setLoading(false);
    }
  };

  const resendOtp = async () => {
    setResending(true);
    setError("");
    try {
      const { data } = await api.post("/auth/resend-otp", {
        email: otpStep.email,
        purpose: otpStep.purpose,
      });
      setSuccess("A fresh 6-digit verification code has been sent.");
      window.setTimeout(() => setSuccess(""), 4000);
      return {
        ok: true,
        expiresInSeconds: data.expiresInSeconds || 300,
        resendCooldownSeconds: data.resendCooldownSeconds || 60,
      };
    } catch (requestError) {
      setError(requestError.response?.data?.message || "Could not resend verification code.");
      return { ok: false };
    } finally {
      setResending(false);
    }
  };

  if (otpStep) {
    return (
      <AuthLayout>
        <motion.div initial={{ opacity: 0, x: 20 }} animate={{ opacity: 1, x: 0 }} className="auth-card p-6 sm:p-8">
          <OtpVerificationCard
            email={otpStep.email}
            title={otpStep.purpose === "register" ? "Verify your account" : "Two-step sign-in"}
            subtitle="Enter the 6-digit verification code sent to"
            submitLabel={otpStep.purpose === "register" ? "Verify & activate account" : "Verify & sign in"}
            expiresInSeconds={otpStep.expiresInSeconds}
            resendCooldownSeconds={otpStep.resendCooldownSeconds}
            loading={loading}
            resending={resending}
            error={error}
            success={success}
            onVerify={verifyOtp}
            onResend={resendOtp}
            onBack={() => { setOtpStep(null); setError(""); setSuccess(""); }}
          />
        </motion.div>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout>
      <motion.div initial={{ opacity: 0, x: 20 }} animate={{ opacity: 1, x: 0 }} className="auth-card p-6 sm:p-8">
        <div className="flex items-center gap-2 text-[#65ff45]">
          <Sparkles size={17} />
          <span className="text-xs font-semibold uppercase tracking-[.2em]">Secure sign in</span>
        </div>
        <h1 className="mt-5 font-[Space_Grotesk] text-3xl font-bold">Welcome back</h1>
        <p className="mt-3 text-sm leading-6 text-zinc-400">Sign in with your password and a 6-digit email verification code.</p>
        {error && (
          <div role="alert" className="mt-5 rounded-xl border border-red-400/30 bg-red-500/10 p-3 text-sm text-red-200">
            <p>{error}</p>
            {unverifiedEmail && (
              <button
                type="button"
                disabled={resending}
                onClick={startRegistrationVerify}
                className="mt-2 font-semibold text-[#65ff45] underline hover:text-white disabled:opacity-60"
              >
                {resending ? "Sending code…" : "Resend verification code"}
              </button>
            )}
          </div>
        )}
        {success && <p role="status" className="mt-5 flex items-center gap-2 rounded-xl border border-[#39ff14]/25 bg-[#39ff14]/10 p-3 text-sm text-[#65ff45]"><CheckCircle2 size={17} />{success}</p>}
        <form onSubmit={submit} className="mt-7 space-y-4">
          <div className="auth-field">
            <Mail className="pointer-events-none absolute left-4 top-[18px] z-10 text-zinc-500" size={18} />
            <input id="login-email" type="email" placeholder=" " value={email} onChange={(event) => setEmail(event.target.value)} required />
            <label htmlFor="login-email">Email address</label>
          </div>
          <div className="auth-field">
            <LockKeyhole className="pointer-events-none absolute left-4 top-[18px] z-10 text-zinc-500" size={18} />
            <input id="login-password" type={show ? "text" : "password"} placeholder=" " value={password} onChange={(event) => setPassword(event.target.value)} required />
            <label htmlFor="login-password">Password</label>
            <button type="button" onClick={() => setShow(!show)} className="absolute right-4 top-[17px] text-zinc-500 hover:text-[#65ff45]" aria-label={show ? "Hide password" : "Show password"}>
              {show ? <EyeOff size={18} /> : <Eye size={18} />}
            </button>
          </div>
          <div className="flex items-center justify-between text-sm">
            <label className="flex cursor-pointer items-center gap-2 text-zinc-400">
              <input type="checkbox" checked={remember} onChange={(event) => setRemember(event.target.checked)} className="accent-[#39ff14]" />
              Remember me
            </label>
            <Link to="/forgot-password" className="text-[#65ff45] hover:underline">Forgot password?</Link>
          </div>
          <button disabled={loading || Boolean(success)} className="auth-primary w-full disabled:bg-zinc-700 disabled:text-zinc-400">
            {loading ? <span className="animate-pulse">Sending sign-in code…</span> : <>Continue <ArrowRight size={17} /></>}
          </button>
        </form>
        <div className="my-6 flex items-center gap-3 text-xs text-zinc-600"><span className="h-px flex-1 bg-white/10" />OR<span className="h-px flex-1 bg-white/10" /></div>
        <GoogleSignIn remember={remember} onSuccess={finish} onError={setError} />
        <p className="mt-7 text-center text-sm text-zinc-400">New to StudyGenie? <Link to="/register" className="font-semibold text-[#65ff45] hover:underline">Create an account</Link></p>
      </motion.div>
    </AuthLayout>
  );
}
