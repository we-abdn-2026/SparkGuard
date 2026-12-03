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

export function PathBoundaryNote() {
  const paths = usePathAccess();
  if (paths?.scope === "local_any") return null;
  return (
    <p className="muted small path-boundary">
      {paths ? (
        <>
          远程路径仅限受管导入目录：<span>{paths.roots.join("、")}</span>。
          请由部署人员先复制文件；可输入目录内的相对路径，禁止软链和目录穿越。
          {!paths.import && "当前账号无权浏览目录或导入主机文件。"}
        </>
      ) : (
        "正在核验路径能力，暂不可浏览或导入。"
      )}
    </p>
  );
}
