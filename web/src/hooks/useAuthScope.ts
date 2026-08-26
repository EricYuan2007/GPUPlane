/** Token scope — gates write controls (submit/cancel/retry/evaluate) for read-only tokens. */

import { useEffect, useState } from "react";
import { api, type WhoamiResp } from "../api";

export function useAuthScope(): { canWrite: boolean; whoami: WhoamiResp | null } {
  const [whoami, setWhoami] = useState<WhoamiResp | null>(null);
  useEffect(() => {
    let alive = true;
    api.get<WhoamiResp>("/auth/whoami")
      .then((w) => alive && setWhoami(w))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);
  return { canWrite: whoami?.can_write ?? false, whoami };
}
