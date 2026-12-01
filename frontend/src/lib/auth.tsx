"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, getToken, Me, setToken } from "./api";

type AuthCtx = {
  me: Me | null;
  loading: boolean;
  can: (perm: string) => boolean;
  login: (email: string, password: string) => Promise<Me | null>;
  logout: () => void;
};

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);

  const loadMe = useCallback(async (): Promise<Me | null> => {
    if (!getToken()) {
      setMe(null);
      setLoading(false);
      return null;
    }
    try {
      const m = await api<Me>("/auth/me");
      setMe(m);
      return m;
    } catch {
      setMe(null);
      return null;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadMe();
  }, [loadMe]);

  const login = async (email: string, password: string) => {
    const form = new FormData();
    form.set("username", email);
    form.set("password", password);
    const res = await api<{ access_token: string }>("/auth/login", { form });
    setToken(res.access_token);
    setLoading(true);
    return loadMe();
  };

  const logout = () => {
    setToken(null);
    setMe(null);
    window.location.href = "/login";
  };

  const can = (perm: string) => !!me?.permissions.includes(perm);

  return <Ctx.Provider value={{ me, loading, can, login, logout }}>{children}</Ctx.Provider>;
}

export function useAuth() {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useAuth outside AuthProvider");
  return ctx;
}
