import { Fragment, useCallback, useContext, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Mail,
  RefreshCw,
  Send,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import api from "../api/axios";
import { AuthContext } from "../context/AuthContext";

const STATUS_STYLES = {
  connected: "border-[#39ff14]/40 bg-[#39ff14]/10 text-[#65ff45]",
  configured: "border-sky-400/35 bg-sky-500/10 text-sky-300",
  unconfigured: "border-zinc-600/50 bg-zinc-800/60 text-zinc-400",
  rate_limited: "border-amber-400/40 bg-amber-500/10 text-amber-300",
  auth_error: "border-red-400/40 bg-red-500/10 text-red-300",
  timeout: "border-orange-400/40 bg-orange-500/10 text-orange-300",
  degraded: "border-red-400/35 bg-red-500/10 text-red-200",
};

const STATUS_LABELS = {
  connected: "Healthy",
  configured: "Key Set",
  unconfigured: "Missing Keys",
  rate_limited: "Rate Limited",
  auth_error: "Auth Error",
  timeout: "Timeout",
  degraded: "Degraded",
};

const formatTime = (iso) => {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return String(iso);
  }
};

export default function AdminEmailDashboard() {
  const { user } = useContext(AuthContext);
  const [providers, setProviders] = useState([]);
  const [currentProvider, setCurrentProvider] = useState(null);
  const [totals, setTotals] = useState({});
  const [sender, setSender] = useState({});
  const [logs, setLogs] = useState([]);
  const [usageRows, setUsageRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [expandedLogId, setExpandedLogId] = useState(null);

  const [testEmail, setTestEmail] = useState(user?.email || "");
  const [testProvider, setTestProvider] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);

  const loadAll = useCallback(async ({ silent = false } = {}) => {
    if (silent) setRefreshing(true);
    else setLoading(true);
    setError("");
    try {
      const [provRes, logsRes, usageRes] = await Promise.all([
        api.get("/admin/email/providers"),
        api.get("/admin/email/logs?limit=50"),
        api.get("/admin/email/usage?days=7"),
      ]);
      setProviders(provRes.data.providers || []);
      setCurrentProvider(provRes.data.currentProvider || null);
      setTotals(provRes.data.totals || {});
      setSender(provRes.data.sender || {});
      setLogs(logsRes.data.logs || []);
      setUsageRows(usageRes.data.rows || []);
    } catch (err) {
      setError(err.response?.data?.message || "Failed to load email provider status.");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const showNotice = (msg) => {
    setNotice(msg);
    window.setTimeout(() => setNotice(""), 3500);
  };

  const toggleProvider = async (provider) => {
    setError("");
    try {
      const { data } = await api.patch(`/admin/email/providers/${provider.key}`, {
        enabled: !provider.enabled,
      });
      setProviders(data.providers || []);
      setCurrentProvider(data.currentProvider || null);
      setTotals(data.totals || {});
      showNotice(`${provider.name} ${!provider.enabled ? "enabled" : "disabled"}.`);
    } catch (err) {
      setError(err.response?.data?.message || "Could not update provider status.");
    }
  };

  const moveProvider = async (index, direction) => {
    const target = index + direction;
    if (target < 0 || target >= providers.length) return;
    const next = [...providers];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    setError("");
    try {
      const { data } = await api.post("/admin/email/providers/reorder", {
        order: next.map((p) => p.key),
      });
      setProviders(data.providers || []);
      setCurrentProvider(data.currentProvider || null);
      showNotice("Provider failover priority updated.");
    } catch (err) {
      setError(err.response?.data?.message || "Could not reorder providers.");
    }
  };

  const sendTest = async (event) => {
    event.preventDefault();
    setTesting(true);
    setTestResult(null);
    setError("");
    try {
      const { data } = await api.post("/admin/email/test", {
        toEmail: testEmail.trim(),
        ...(testProvider ? { providerKey: testProvider } : {}),
      });
      setTestResult({ ok: true, message: data.message, attempts: data.attempts || [] });
      await loadAll({ silent: true });
    } catch (err) {
      const data = err.response?.data || {};
      setTestResult({
        ok: false,
        message: data.message || "Test email failed.",
        attempts: data.attempts || [],
      });
      await loadAll({ silent: true });
    } finally {
      setTesting(false);
    }
  };

  if (user && user.role !== "admin") {
    return (
      <div className="mx-auto max-w-xl rounded-2xl border border-red-400/30 bg-red-500/10 p-8 text-center">
        <ShieldAlert className="mx-auto text-red-300" size={36} />
        <h1 className="mt-4 font-[Space_Grotesk] text-2xl font-bold text-white">Administrator access required</h1>
        <p className="mt-2 text-sm text-zinc-300">
          Add your email to <code className="rounded bg-black/40 px-1.5 py-0.5 text-[#65ff45]">ADMIN_EMAILS</code> on the server or set your user role to <code className="rounded bg-black/40 px-1.5 py-0.5 text-[#65ff45]">admin</code>.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-6 pb-10">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[.22em] text-[#65ff45]">Admin Monitoring</p>
          <h1 className="mt-1 font-[Space_Grotesk] text-3xl font-bold text-white">Email Failover &amp; OTP Gateway</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Six-provider sequential failover · Sender: <span className="text-zinc-200">{sender.fromName || "StudyGenie AI"} &lt;{sender.fromEmail || "—"}&gt;</span>
          </p>
        </div>
        <button
          onClick={() => loadAll({ silent: true })}
          disabled={refreshing || loading}
          className="inline-flex items-center gap-2 rounded-xl border border-white/15 bg-white/[.04] px-4 py-2.5 text-sm font-medium text-white transition hover:border-[#39ff14]/50 disabled:opacity-60"
        >
          <RefreshCw size={16} className={refreshing ? "animate-spin" : ""} /> Refresh
        </button>
      </div>

      {error && <p role="alert" className="rounded-xl border border-red-400/30 bg-red-500/10 p-3 text-sm text-red-200">{error}</p>}
      {notice && <p role="status" className="rounded-xl border border-[#39ff14]/30 bg-[#39ff14]/10 p-3 text-sm text-[#65ff45]">{notice}</p>}

      {/* KPI Summary Cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        {[
          ["Active Provider", currentProvider ? currentProvider.toUpperCase() : "NONE", Activity, "text-[#65ff45]"],
          ["Attempted", totals.attempted ?? 0, Mail, "text-white"],
          ["Sent", totals.succeeded ?? 0, CheckCircle2, "text-[#65ff45]"],
          ["Failures", totals.failed ?? 0, XCircle, "text-red-300"],
          ["Rate Limits", totals.rateLimitErrors ?? 0, AlertTriangle, "text-amber-300"],
        ].map(([label, value, Icon, accent]) => (
          <div key={label} className="neon-card rounded-2xl p-4">
            <div className="flex items-center justify-between text-xs text-zinc-400">
              <span>{label}</span>
              <Icon size={15} className={accent} />
            </div>
            <p className={`mt-3 font-[Space_Grotesk] text-2xl font-bold ${accent}`}>{value}</p>
          </div>
        ))}
      </div>

      {/* Providers Priority List */}
      <section className="neon-card rounded-2xl p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-[Space_Grotesk] text-lg font-bold text-white">Provider Priority &amp; Health</h2>
          <span className="text-xs text-zinc-400">
            {totals.configuredCount ?? 0}/6 configured · {totals.enabledCount ?? 0}/6 enabled · API secrets are never exposed
          </span>
        </div>

        {loading ? (
          <p className="py-6 text-sm text-zinc-400">Loading provider status…</p>
        ) : (
          <div className="space-y-3">
            {providers.map((provider, index) => {
              const badgeClass = STATUS_STYLES[provider.connectivityStatus] || STATUS_STYLES.unconfigured;
              const quotaPct = provider.dailyLimit > 0
                ? Math.min(100, Math.round((provider.todayUsage.succeeded / provider.dailyLimit) * 100))
                : 0;
              return (
                <div
                  key={provider.key}
                  className={`rounded-xl border p-4 transition ${
                    provider.isCurrentActive
                      ? "border-[#39ff14]/45 bg-[#39ff14]/[.04]"
                      : "border-white/10 bg-white/[.02]"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-3">
                      <span className="grid h-8 w-8 place-items-center rounded-lg bg-white/10 font-mono text-sm font-bold text-white">
                        {index + 1}
                      </span>
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="font-semibold text-white">{provider.name}</h3>
                          <span className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${badgeClass}`}>
                            {STATUS_LABELS[provider.connectivityStatus] || provider.connectivityStatus}
                          </span>
                          {provider.isCurrentActive && (
                            <span className="rounded-full bg-[#39ff14] px-2 py-0.5 text-[10px] font-bold uppercase text-[#071006]">
                              In Use
                            </span>
                          )}
                        </div>
                        <p className="mt-1 text-xs text-zinc-500">{provider.setupNotes}</p>
                        {provider.missingEnvVars?.length > 0 && (
                          <p className="mt-1 text-xs text-amber-300/90">
                            Missing env: {provider.missingEnvVars.join(", ")}
                          </p>
                        )}
                      </div>
                    </div>

                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={index === 0}
                        onClick={() => moveProvider(index, -1)}
                        aria-label={`Move ${provider.name} up`}
                        className="rounded-lg border border-white/10 p-2 text-zinc-300 hover:border-[#39ff14]/50 disabled:opacity-30"
                      >
                        <ArrowUp size={15} />
                      </button>
                      <button
                        type="button"
                        disabled={index === providers.length - 1}
                        onClick={() => moveProvider(index, 1)}
                        aria-label={`Move ${provider.name} down`}
                        className="rounded-lg border border-white/10 p-2 text-zinc-300 hover:border-[#39ff14]/50 disabled:opacity-30"
                      >
                        <ArrowDown size={15} />
                      </button>
                      <button
                        type="button"
                        onClick={() => toggleProvider(provider)}
                        className={`rounded-lg px-3 py-2 text-xs font-semibold transition ${
                          provider.enabled
                            ? "bg-[#39ff14]/15 text-[#65ff45] hover:bg-[#39ff14]/25"
                            : "bg-zinc-800 text-zinc-400 hover:bg-zinc-700"
                        }`}
                      >
                        {provider.enabled ? "Enabled" : "Disabled"}
                      </button>
                    </div>
                  </div>

                  <div className="mt-4 grid grid-cols-2 gap-3 text-xs sm:grid-cols-5">
                    <div><span className="text-zinc-500">Attempted</span><p className="mt-0.5 font-semibold text-white">{provider.attempted}</p></div>
                    <div><span className="text-zinc-500">Sent</span><p className="mt-0.5 font-semibold text-[#65ff45]">{provider.succeeded}</p></div>
                    <div><span className="text-zinc-500">Failed</span><p className="mt-0.5 font-semibold text-red-300">{provider.failed}</p></div>
                    <div><span className="text-zinc-500">Rate Limits</span><p className="mt-0.5 font-semibold text-amber-300">{provider.rateLimitErrors}</p></div>
                    <div><span className="text-zinc-500">Last Error</span><p className="mt-0.5 text-zinc-300">{formatTime(provider.lastErrorAt)}</p></div>
                  </div>

                  <div className="mt-3">
                    <div className="mb-1 flex justify-between text-[11px] text-zinc-400">
                      <span>Daily usage: {provider.todayUsage.succeeded} / {provider.dailyLimit || "∞"}</span>
                      <span>{quotaPct}%</span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
                      <div className="h-full rounded-full bg-[#39ff14]" style={{ width: `${quotaPct}%` }} />
                    </div>
                  </div>

                  {provider.lastError && (
                    <p className="mt-2.5 rounded-lg bg-red-500/10 px-3 py-1.5 text-xs text-red-200">
                      Last error: {provider.lastError}
                    </p>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Test Email & Daily Usage */}
      <div className="grid gap-5 lg:grid-cols-2">
        <section className="neon-card rounded-2xl p-5">
          <h2 className="font-[Space_Grotesk] text-lg font-bold text-white">Send Test Email</h2>
          <p className="mt-1 text-xs text-zinc-400">Verify automatic failover or test a single provider directly.</p>
          <form onSubmit={sendTest} className="mt-4 space-y-3">
            <input
              type="email"
              required
              value={testEmail}
              onChange={(e) => setTestEmail(e.target.value)}
              placeholder="Recipient email"
              className="w-full rounded-xl border border-white/15 bg-[#101513] px-3.5 py-2.5 text-sm text-white outline-none focus:border-[#39ff14]"
            />
            <select
              value={testProvider}
              onChange={(e) => setTestProvider(e.target.value)}
              className="w-full rounded-xl border border-white/15 bg-[#101513] px-3.5 py-2.5 text-sm text-zinc-200 outline-none focus:border-[#39ff14]"
            >
              <option value="">Automatic Failover (Priority Order)</option>
              {providers.map((p) => (
                <option key={p.key} value={p.key}>{p.name}</option>
              ))}
            </select>
            <button
              type="submit"
              disabled={testing}
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-[#39ff14] px-4 py-2.5 text-sm font-bold text-[#071006] transition hover:brightness-110 disabled:bg-zinc-700 disabled:text-zinc-400"
            >
              <Send size={15} /> {testing ? "Sending test email…" : "Send test email"}
            </button>
          </form>
          {testResult && (
            <div className={`mt-4 rounded-xl border p-3 text-xs ${
              testResult.ok
                ? "border-[#39ff14]/35 bg-[#39ff14]/10 text-[#65ff45]"
                : "border-red-400/30 bg-red-500/10 text-red-200"
            }`}>
              <p className="font-semibold">{testResult.message}</p>
              {testResult.attempts?.length > 0 && (
                <ul className="mt-2 space-y-1 text-zinc-300">
                  {testResult.attempts.map((a, i) => (
                    <li key={i}>
                      <span className="font-mono uppercase">{a.provider}</span>: {a.outcome}
                      {a.errorMessage ? ` — ${a.errorMessage}` : ""}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </section>

        <section className="neon-card rounded-2xl p-5">
          <h2 className="font-[Space_Grotesk] text-lg font-bold text-white">Daily Usage (Last 7 Days)</h2>
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-white/10 text-zinc-400">
                  <th className="py-2 pr-3">Date (UTC)</th>
                  <th className="py-2 pr-3">Sent</th>
                  <th className="py-2">Failed</th>
                </tr>
              </thead>
              <tbody>
                {usageRows.map((row) => (
                  <tr key={row.date} className="border-b border-white/5 text-zinc-200">
                    <td className="py-2 pr-3 font-mono">{row.date}</td>
                    <td className="py-2 pr-3 font-semibold text-[#65ff45]">{row.totalSent}</td>
                    <td className="py-2 font-semibold text-red-300">{row.totalFailed}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* Delivery Logs */}
      <section className="neon-card rounded-2xl p-5">
        <h2 className="font-[Space_Grotesk] text-lg font-bold text-white">Recent Delivery Logs</h2>
        <p className="mt-1 text-xs text-zinc-400">Recipient addresses are masked. OTP codes and API secrets are never logged.</p>
        <div className="mt-4 overflow-x-auto">
          {logs.length === 0 ? (
            <p className="py-6 text-sm text-zinc-500">No email delivery logs recorded yet.</p>
          ) : (
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-white/10 text-zinc-400">
                  <th className="py-2 pr-3">Time</th>
                  <th className="py-2 pr-3">Purpose</th>
                  <th className="py-2 pr-3">Recipient</th>
                  <th className="py-2 pr-3">Provider</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2">Trace</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((log) => {
                  const id = log._id || log.requestId;
                  const open = expandedLogId === id;
                  return (
                    <Fragment key={id}>
                      <tr className="border-b border-white/5 text-zinc-200">
                        <td className="py-2.5 pr-3 whitespace-nowrap text-zinc-400">{formatTime(log.createdAt)}</td>
                        <td className="py-2.5 pr-3 font-mono">{log.purpose}</td>
                        <td className="py-2.5 pr-3">{log.toEmailMasked}</td>
                        <td className="py-2.5 pr-3 uppercase text-[#65ff45]">{log.providerUsed || "—"}</td>
                        <td className="py-2.5 pr-3">
                          <span className={log.status === "sent" ? "text-[#65ff45]" : log.status === "uncertain_timeout" ? "text-amber-300" : "text-red-300"}>
                            {log.status}
                          </span>
                        </td>
                        <td className="py-2.5">
                          <button
                            type="button"
                            onClick={() => setExpandedLogId(open ? null : id)}
                            className="inline-flex items-center gap-1 text-zinc-400 hover:text-white"
                          >
                            {log.attempts?.length || 0} {open ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                          </button>
                        </td>
                      </tr>
                      {open && (
                        <tr key={`${id}-trace`} className="bg-black/30">
                          <td colSpan={6} className="p-3 text-xs text-zinc-300">
                            {log.errorMessage && <p className="mb-2 text-red-200">Summary: {log.errorMessage}</p>}
                            <ul className="space-y-1">
                              {(log.attempts || []).map((a, idx) => (
                                <li key={idx} className="font-mono">
                                  {idx + 1}. {a.provider} → {a.outcome}
                                  {a.statusCode ? ` (${a.statusCode})` : ""}
                                  {a.durationMs ? ` · ${a.durationMs}ms` : ""}
                                  {a.errorMessage ? ` · ${a.errorMessage}` : ""}
                                </li>
                              ))}
                            </ul>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
}
