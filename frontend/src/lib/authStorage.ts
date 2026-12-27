/**
 * Where the login token and user live in the browser.
 *
 * Kept separate from React so lib/api.ts can read the token for every request
 * and log the user out when the backend answers 401.
 */

export interface AuthUser {
  id: string;
  email: string;
  username: string;
  first_name: string;
  last_name: string;
}

export interface StoredAuth {
  token: string;
  user: AuthUser;
}

export const AUTH_STORAGE_KEY = "aquafield_auth";
/** Old key from the Java login (user only, no token). No longer valid. */
export const LEGACY_AUTH_STORAGE_KEY = "aquafield_user";

type Listener = () => void;
const clearedListeners = new Set<Listener>();

function isStoredAuth(value: unknown): value is StoredAuth {
  if (!value || typeof value !== "object") return false;
  const v = value as Partial<StoredAuth>;
  return (
    typeof v.token === "string" &&
    v.token.length > 0 &&
    !!v.user &&
    typeof v.user.id === "string" &&
    typeof v.user.email === "string" &&
    typeof v.user.username === "string"
  );
}

export function loadAuth(): StoredAuth | null {
  try {
    const raw = localStorage.getItem(AUTH_STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    return isStoredAuth(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function saveAuth(auth: StoredAuth): void {
  try {
    localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(auth));
  } catch {
    // Storage blocked (private mode etc.): the login lasts until reload.
  }
}

/** Remove the saved login and tell listeners (e.g. AuthProvider) about it. */
export function clearAuth(): void {
  try {
    localStorage.removeItem(AUTH_STORAGE_KEY);
  } catch {
    // ignore
  }
  clearedListeners.forEach((fn) => fn());
}

/** Drop the old Java-era login so those users see the sign-in page. */
export function removeLegacyAuth(): void {
  try {
    localStorage.removeItem(LEGACY_AUTH_STORAGE_KEY);
  } catch {
    // ignore
  }
}

export function onAuthCleared(fn: Listener): () => void {
  clearedListeners.add(fn);
  return () => {
    clearedListeners.delete(fn);
  };
}
