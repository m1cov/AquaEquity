import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { api, authApi } from "@/lib/api";
import {
  AUTH_STORAGE_KEY,
  LEGACY_AUTH_STORAGE_KEY,
  loadAuth,
  saveAuth,
  type StoredAuth,
} from "@/lib/authStorage";
import { AuthProvider, useAuth } from "@/hooks/useAuth";

const AUTH: StoredAuth = {
  token: "tok-123",
  user: { id: "u-1", email: "ana@example.com", username: "ana", first_name: "Ana", last_name: "P" },
};

function jsonResponse(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const fetchMock = vi.fn();

beforeEach(() => {
  localStorage.clear();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function sentHeaders(): Record<string, string> {
  const init = fetchMock.mock.calls[0][1] as RequestInit;
  return init.headers as Record<string, string>;
}

describe("API client and login token", () => {
  it("sends the saved token as a Bearer header", async () => {
    saveAuth(AUTH);
    fetchMock.mockResolvedValue(jsonResponse(200, []));
    await api.listAlerts();
    expect(sentHeaders().Authorization).toBe("Bearer tok-123");
  });

  it("sends no Authorization header when logged out", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, []));
    await api.listFarms();
    expect(sentHeaders().Authorization).toBeUndefined();
  });

  it("clears the saved login on a 401", async () => {
    saveAuth(AUTH);
    fetchMock.mockResolvedValue(jsonResponse(401, { detail: "Not logged in or session expired." }));
    await expect(api.listAlerts()).rejects.toThrow("Not logged in or session expired.");
    expect(loadAuth()).toBeNull();
  });

  it("shows a readable message for validation errors", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(422, { detail: [{ loc: ["body", "email"], msg: "String should match pattern" }] }),
    );
    await expect(authApi.login("x", "y")).rejects.toThrow("email: String should match pattern");
  });

  it("register sends snake_case fields (no more fristName typo)", async () => {
    fetchMock.mockResolvedValue(jsonResponse(201, { access_token: "t", token_type: "bearer", user: AUTH.user }));
    await authApi.register({
      first_name: "Ana", last_name: "P", email: "ana@example.com",
      username: "ana", password: "secret123", phone_number: "",
    });
    const body = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
    expect(body.first_name).toBe("Ana");
    expect(body).not.toHaveProperty("fristName");
  });
});

describe("saved login", () => {
  it("ignores broken or old-format data", () => {
    localStorage.setItem(AUTH_STORAGE_KEY, "not json");
    expect(loadAuth()).toBeNull();
    localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ user: { id: 1 } }));
    expect(loadAuth()).toBeNull();
  });
});

function WhoAmI() {
  const { user } = useAuth();
  return <div>{user ? `user:${user.username}` : "logged-out"}</div>;
}

describe("AuthProvider", () => {
  it("drops the old Java login (no token) so the user must sign in again", () => {
    localStorage.setItem(
      LEGACY_AUTH_STORAGE_KEY,
      JSON.stringify({ id: 7, email: "old@example.com", username: "old" }),
    );
    render(<AuthProvider><WhoAmI /></AuthProvider>);
    expect(screen.getByText("logged-out")).toBeInTheDocument();
    expect(localStorage.getItem(LEGACY_AUTH_STORAGE_KEY)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("restores a saved login and logs out when the token is rejected", async () => {
    saveAuth(AUTH);
    let respond!: (r: Response) => void;
    fetchMock.mockReturnValue(new Promise<Response>((resolve) => { respond = resolve; }));

    render(<AuthProvider><WhoAmI /></AuthProvider>);
    expect(screen.getByText("user:ana")).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/auth\/me$/);

    await act(async () => {
      respond(jsonResponse(401, { detail: "expired" }));
    });
    expect(await screen.findByText("logged-out")).toBeInTheDocument();
  });

  it("stays logged in if the backend is unreachable", async () => {
    saveAuth(AUTH);
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    render(<AuthProvider><WhoAmI /></AuthProvider>);
    await act(async () => {});
    expect(screen.getByText("user:ana")).toBeInTheDocument();
  });
});
