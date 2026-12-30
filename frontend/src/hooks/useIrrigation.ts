import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/hooks/useAuth";

export const IRRIGATION_QUERY_KEY = ["irrigation"] as const;

/** Irrigation recorded on the logged-in user's farms in the last `days` days. */
export function useMyIrrigation(days = 30) {
  const { user } = useAuth();
  return useQuery({
    queryKey: [...IRRIGATION_QUERY_KEY, user?.id ?? null, days],
    queryFn: () => api.listIrrigation({ days }),
    enabled: !!user,
  });
}
