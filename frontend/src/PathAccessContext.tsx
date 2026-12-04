import { createContext, useContext } from "react";

export type PathCapabilities = {
  scope: "local_any" | "managed_imports";
  roots: string[];
  browse: boolean;
  import: boolean;
  symlinks: boolean;
};

export const PathAccessContext = createContext<PathCapabilities | undefined>(
  undefined,
);

export function usePathAccess() {
  return useContext(PathAccessContext);
}

export function withinPathBoundary(value: string, paths: PathCapabilities) {
  if (paths.scope === "local_any" || !value) return true;
  const windows = paths.roots.some((root) => /^[A-Za-z]:/.test(root));
  const normalize = (path: string) =>
    windows ? path.replaceAll("\\", "/").toLowerCase() : path;
  value = normalize(value);
  if ((!windows && value.includes("\\")) || value.split("/").includes(".."))
    return false;
  if (!value.startsWith("/") && !/^[a-z]:/.test(value))
    return !value.startsWith("~");
  return paths.roots.some(
    (root) =>
      value === normalize(root) || value.startsWith(`${normalize(root)}/`),
  );
}
