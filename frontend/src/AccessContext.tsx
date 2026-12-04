import { createContext, useContext } from "react";

export type AccessProfile = "workstation" | "edge" | "lab" | "fleet";
export type Access = {
  profile?: AccessProfile;
  capabilities?: Record<string, Record<string, boolean>>;
  mode?: "local" | "edge" | "fleet";
  user?: { username: string; role: string } | null;
  authenticated?: boolean;
};
const AccessContext = createContext<Access>({ profile: "workstation" });
export const AccessProvider = AccessContext.Provider;
export function useAccess() {
  const access = useContext(AccessContext);
  return {
    ...access,
    can: (module: string, action: string) =>
      access.capabilities?.[module]?.[action] === true,
  };
}
