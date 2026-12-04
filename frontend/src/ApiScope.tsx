import { createContext, useContext } from "react";
import { scopedApi } from "./api";

export const ApiScope = createContext<"" | "/lab">("");
const production = scopedApi("");
const lab = scopedApi("/lab");
export function useApi() {
  return useContext(ApiScope) === "/lab" ? lab : production;
}
