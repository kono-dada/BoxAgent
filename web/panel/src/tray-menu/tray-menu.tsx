import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import type { TrayMenuLeafItem, TrayMenuModel } from "../types";
import "./tray-menu.css";

function TrayMenu() {
  const [model, setModel] = useState<TrayMenuModel>({ title: "BoxAgent", items: [] });
  const [displaysExpanded, setDisplaysExpanded] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const bridge = window.boxagent;

  useEffect(() => {
    const stop = bridge.onTrayMenu?.((next) => {
      if (next && typeof next === "object") setModel(next);
    });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        bridge.desktopAction("tray-menu-close");
      }
    };
    document.addEventListener("keydown", onKeyDown);
    bridge.desktopAction("tray-menu-ready");
    return () => {
      stop?.();
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [bridge]);

  useLayoutEffect(() => {
    const node = rootRef.current;
    if (!node) return;
    const reportHeight = () => {
      const height = Math.ceil(node.scrollHeight) + 12;
      if (height > 0) bridge.desktopAction("tray-menu-resize", { height });
    };
    reportHeight();
    const observer = new ResizeObserver(reportHeight);
    observer.observe(node);
    return () => observer.disconnect();
  }, [bridge, model, displaysExpanded]);

  function trigger(item: TrayMenuLeafItem) {
    if (item.enabled === false || !item.id) return;
    bridge.desktopAction("tray-menu-action", { id: item.id });
  }

  return (
    <div className="tray-popover-shell">
      <div className="tray-popover" ref={rootRef} role="menu" aria-label={model.title || "BoxAgent"}>
        <div className="tray-popover-list">
          {(model.items || []).map((item, index) => {
            if (item.type === "separator") {
              return <div className="tray-separator" key={`sep-${index}`} role="separator" />;
            }
            if (item.type === "submenu") {
              return (
                <div className="tray-submenu-block" key={item.id || `sub-${index}`}>
                  <button
                    type="button"
                    className="tray-item tray-submenu-trigger"
                    aria-expanded={displaysExpanded}
                    onClick={() => setDisplaysExpanded((open) => !open)}
                  >
                    <span className="tray-check" aria-hidden="true" />
                    <span className="tray-label">{item.label}</span>
                    <span className="tray-chevron" aria-hidden="true">
                      {displaysExpanded ? "▾" : "▸"}
                    </span>
                  </button>
                  {displaysExpanded && (
                    <div className="tray-submenu-items" role="group" aria-label={item.label}>
                      {(item.items || []).map((child, childIndex) => {
                        if (child.type === "separator") {
                          return <div className="tray-separator compact" key={`csep-${childIndex}`} role="separator" />;
                        }
                        if (child.type === "hint") {
                          return (
                            <div className="tray-hint" key={`hint-${childIndex}`}>
                              {child.label}
                            </div>
                          );
                        }
                        return (
                          <button
                            type="button"
                            key={child.id || `child-${childIndex}`}
                            className="tray-item tray-subitem"
                            disabled={child.enabled === false}
                            role="menuitemradio"
                            aria-checked={Boolean(child.checked)}
                            onClick={() => trigger(child)}
                          >
                            <span className="tray-check" aria-hidden="true">
                              {child.checked ? "✓" : ""}
                            </span>
                            <span className="tray-label">{child.label}</span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            }
            const role = item.type === "checkbox" ? "menuitemcheckbox" : "menuitem";
            const indicator =
              item.type === "checkbox"
                ? item.checked
                  ? "✓"
                  : ""
                : item.active
                  ? "•"
                  : "";
            return (
              <button
                type="button"
                key={item.id || `item-${index}`}
                className={`tray-item${item.danger ? " danger" : ""}${item.active ? " active" : ""}`}
                disabled={item.enabled === false}
                role={role}
                aria-checked={item.type === "checkbox" ? Boolean(item.checked) : undefined}
                onClick={() => trigger(item)}
              >
                <span className="tray-check" aria-hidden="true">
                  {indicator}
                </span>
                <span className="tray-label">{item.label}</span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}

createRoot(document.getElementById("app")!).render(<TrayMenu />);
