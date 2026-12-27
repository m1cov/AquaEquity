import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { authApi } from "@/lib/api";
import {
  clearAuth,
  loadAuth,
  onAuthCleared,
  removeLegacyAuth,
  saveAuth,
  type AuthUser,
  type StoredAuth,
} from "@/lib/authStorage";

export type { AuthUser };

interface AuthCtx {
  user: AuthUser | null;
  loading: false;
  signIn: (auth: StoredAuth) => void;
  signOut: () => void;
}

const Ctx = createContext<AuthCtx>({
  user: null,
  loading: false,
  signIn: () => {},
  signOut: () => {},
});

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(() => {
    removeLegacyAuth();
    return loadAuth()?.user ?? null;
  });

  // Any 401 from the API clears the stored login; mirror that in React state.
  useEffect(() => onAuthCleared(() => setUser(null)), []);

  // On app start, check the saved token is still valid (a 401 logs out).
  useEffect(() => {
    if (!loadAuth()) return;
    authApi.me().catch(() => {
      // 401 is handled by clearAuth() inside the API client; other errors
      // (backend down) keep the user signed in.
    });
  }, []);

  function signIn(auth: StoredAuth) {
    saveAuth(auth);
    setUser(auth.user);
  }

  function signOut() {
    clearAuth();
  }

  return (
    <Ctx.Provider value={{ user, loading: false, signIn, signOut }}>
      {children}
    </Ctx.Provider>
  );
}

export const useAuth = () => useContext(Ctx);
