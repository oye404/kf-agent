import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { describe, it } from "node:test";

const source = await readFile(new URL("./workspace-switcher.tsx", import.meta.url), "utf8");

describe("workspace switcher config", () => {
  it("contains dashboard and workbench destinations", async () => {
    assert.match(source, /key:\s*"dashboard"[\s\S]*href:\s*"\/dashboard"[\s\S]*labelKey:\s*"workspace\.dashboard"/);
    assert.match(source, /key:\s*"workbench"[\s\S]*href:\s*"\/workbench"[\s\S]*labelKey:\s*"workspace\.workbench"/);
  });

  it("renders a visible segmented toggle between the two workspaces", async () => {
    assert.match(source, /WorkspaceSegmentedToggle/);
    assert.match(source, /workspaceOptions\.map\(\(item\)/);
    assert.match(source, /item\.key === currentWorkspace/);
  });

  it("highlights the active workspace in the segmented control", async () => {
    assert.match(source, /active\s*\?\s*"bg-sidebar-primary text-sidebar-primary-foreground shadow-sm"/);
  });

  it("keeps the workspace dropdown with a switch-workspace group", async () => {
    assert.match(source, /<DropdownMenuGroup>[\s\S]*<DropdownMenuLabel>\{t\("workspace\.switchWorkspace"\)\}<\/DropdownMenuLabel>/);
  });

  it("does not auto-open the rail menu from focus or hover events", async () => {
    assert.doesNotMatch(source, /onFocus=\{openHoverMenu\}/);
    assert.doesNotMatch(source, /onBlur=\{closeHoverMenu\}/);
    assert.doesNotMatch(source, /onPointerEnter=\{openHoverMenu\}/);
    assert.doesNotMatch(source, /onPointerLeave=\{closeHoverMenu\}/);
    assert.doesNotMatch(source, /hoverOpen/);
  });

  it("uses icon-only segments with tooltips in the rail variant", async () => {
    assert.match(source, /variant === "rail"[\s\S]*Tooltip/);
    assert.match(source, /TooltipContent side="right"/);
  });
});
