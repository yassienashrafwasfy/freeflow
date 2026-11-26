import { useRef, useState, type SyntheticEvent } from "react";
import { api } from "../lib/api";
import { authMessage } from "../lib/errors";

type Mode = "login" | "register";

const COPY = {
  login: {
    title: "Log In to Freeflow",
    submit: "Log In",
    busy: "Signing In…",
    switchPrompt: "New here?",
    switchAction: "Create an account",
    password: "current-password",
  },
  register: {
    title: "Create Your Account",
    submit: "Create Account",
    busy: "Creating Account…",
    switchPrompt: "Already have an account?",
    switchAction: "Log in",
    password: "new-password",
  },
} as const;

function Mark() {
  // Four corner brackets: the bounding box you draw around an object.
  return (
    <svg className="auth-mark" viewBox="0 0 24 24" width="28" height="28" aria-hidden="true">
      <path
        d="M3 9V5a2 2 0 0 1 2-2h4M15 3h4a2 2 0 0 1 2 2v4M21 15v4a2 2 0 0 1-2 2h-4M9 21H5a2 2 0 0 1-2-2v-4"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
      />
      <circle cx="12" cy="12" r="2.5" fill="currentColor" />
    </svg>
  );
}

export function Auth({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const passwordRef = useRef<HTMLInputElement>(null);
  const copy = COPY[mode];

  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (mode === "register") await api.register(email, password);
      await api.login(email, password);
      onDone();
    } catch (err) {
      setError(authMessage(err));
      setBusy(false);
      passwordRef.current?.focus();
      passwordRef.current?.select();
    }
  };

  return (
    <main className="auth">
      <div className="auth-card">
        <div className="auth-brand">
          <Mark />
          <span>freeflow</span>
        </div>
        <h1>{copy.title}</h1>
        <p className="auth-lede">
          Label images for object detection, then export to COCO, YOLO or VOC.
        </p>
        <form
          className="auth-form"
          aria-busy={busy}
          onSubmit={(e) => {
            void submit(e);
          }}
        >
          <div className="field">
            <label htmlFor="auth-email">Email</label>
            <input
              id="auth-email"
              name="email"
              type="email"
              autoComplete="email"
              inputMode="email"
              autoCapitalize="none"
              spellCheck={false}
              placeholder="you@example.com"
              required
              readOnly={busy}
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
              }}
            />
          </div>
          <div className="field">
            <label htmlFor="auth-password">Password</label>
            <input
              id="auth-password"
              name="password"
              type="password"
              ref={passwordRef}
              autoComplete={copy.password}
              minLength={mode === "register" ? 8 : undefined}
              maxLength={128}
              required
              readOnly={busy}
              aria-describedby={mode === "register" ? "auth-password-hint" : undefined}
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
              }}
            />
            {mode === "register" && (
              <p className="field-hint" id="auth-password-hint">
                8–128 characters.
              </p>
            )}
          </div>
          {error && (
            <p className="auth-error" role="alert">
              {error}
            </p>
          )}
          <button className="btn" type="submit" disabled={busy}>
            {busy && <span className="spinner" aria-hidden="true" />}
            {busy ? copy.busy : copy.submit}
          </button>
        </form>
        <p className="auth-switch">
          {copy.switchPrompt}{" "}
          <button
            className="link"
            type="button"
            disabled={busy}
            onClick={() => {
              setMode(mode === "login" ? "register" : "login");
              setError("");
            }}
          >
            {copy.switchAction}
          </button>
        </p>
      </div>
    </main>
  );
}
