import type { User } from "../types/api";

// The login token lives in an HttpOnly cookie that this code can never read (so an XSS bug can't steal it).
// To still show the signed-in user instantly on page load — even while the free backend wakes up —
// only the PUBLIC profile (login, name, avatar) is remembered here. It is a display hint, not a credential:
// every API call is checked by the server, and the hint is replaced by GET /auth/me as soon as it answers.
const HINT_KEY = "ghgpt:user";
const OLD_TOKEN_KEY = "ghgpt:token"; // tokens used to be stored here — removed on sight

export function loadUserHint(): User | null {
  try {
    localStorage.removeItem(OLD_TOKEN_KEY);
    const raw = localStorage.getItem(HINT_KEY);
    const u = raw ? (JSON.parse(raw) as Partial<User>) : null;
    return u && typeof u.login === "string" ? { login: u.login, name: u.name ?? u.login, avatar_url: u.avatar_url ?? "" } : null;
  } catch {
    return null;
  }
}

export function saveUserHint(user: User) {
  try {
    localStorage.setItem(HINT_KEY, JSON.stringify({ login: user.login, name: user.name, avatar_url: user.avatar_url }));
  } catch {
    /* storage blocked — the app still works, it just checks with the server first */
  }
}

export function clearUserHint() {
  try {
    localStorage.removeItem(HINT_KEY);
  } catch {
    /* ignore */
  }
}

// After GitHub login the backend sets the cookie and redirects to  /#login=ok  (or  /#auth_error=...).
// Nothing secret is ever in the URL; the hash is wiped from the address bar either way.
export function consumeLoginRedirect(): { error: string | null; justLoggedIn: boolean } {
  const params = new URLSearchParams(window.location.hash.slice(1));
  const error = params.get("auth_error");
  const justLoggedIn = params.get("login") === "ok";
  if (justLoggedIn || error) history.replaceState(null, "", window.location.pathname + window.location.search);
  return { error, justLoggedIn };
}
