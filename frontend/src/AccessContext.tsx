import { createContext, useContext } from "react";

export type AccessProfile = "workstation" | "edge" | "lab" | "fleet";
export type Access = {
  profile?: AccessProfile;
  capabilities?: { lab?: boolean } & {
    [module: string]: Record<string, boolean> | boolean | undefined;
  };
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
    can: (module: string, action: string) => {
      const grants = access.capabilities?.[module];
      return typeof grants === "object" && grants[action] === true;
    },
  };
}
