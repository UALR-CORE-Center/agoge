import ComputerOutlined from "@mui/icons-material/ComputerOutlined";
import HubOutlined from "@mui/icons-material/HubOutlined";
import MemoryOutlined from "@mui/icons-material/MemoryOutlined";
import ShieldOutlined from "@mui/icons-material/ShieldOutlined";
import Terminal from "@mui/icons-material/Terminal";
import {useTheme} from "@mui/material";
import {useEffect, useId, useMemo, useRef, useState} from "react";
import type {CSSProperties, FocusEvent, KeyboardEvent, PointerEvent, ReactNode} from "react";
import type {WorkoutTopology, WorkoutTopologyNode} from "../../../services/Workout/workout.model";
import {ServerStates} from "../../../types/AgogeStates";
import {layoutLabMap} from "./labMapLayout";
import "./studentLabMap.css";

interface StudentLabMapProps {
    topology: WorkoutTopology;
    getDeviceSummary?: (node: WorkoutTopologyNode) => string | undefined;
    renderConnectionAction?: (node: WorkoutTopologyNode) => ReactNode;
}

const groupNames = {cloud: "Cloud lab", physical: "Physical lab"} as const;
const initialCamera = {x: 0, y: 0, zoom: 1};

function deviceRole(node: WorkoutTopologyNode) {
    if (node.kind === "subnet") return "Private network";
    if (node.kind === "gateway") return node.group === "cloud" ? "Cloud gateway" : "Site gateway";
    if (node.group === "physical") return "Physical device";
    return node.scope === "shared" ? "Shared workstation" : "Student workstation";
}

function DeviceIcon({node, summary}: {node: WorkoutTopologyNode; summary?: string}) {
    const Icon = node.kind === "subnet" ? HubOutlined
        : node.kind === "gateway" ? ShieldOutlined
            : node.group === "physical" ? MemoryOutlined
                : node.connections?.[0]?.protocol === "ssh" || /^SSH\b/i.test(summary ?? "") ? Terminal : ComputerOutlined;
    return <span className="lab-map-icon" data-group={node.group} aria-hidden="true"><Icon fontSize="small" /></span>;
}

function connectionStatus(node: WorkoutTopologyNode) {
    switch (String(node.state ?? "").toLowerCase()) {
        case String(ServerStates.RUNNING): case "running": return "Running";
        case String(ServerStates.STARTING): case "starting": return "Starting";
        case String(ServerStates.STOPPING): case "stopping": return "Stopping";
        case String(ServerStates.STOPPED): case "stopped": return "Stopped";
        default: return "Connection available when running";
    }
}

function DeviceDetails({node, networks, summary, action, tunnel}: {
    node: WorkoutTopologyNode;
    networks: string[];
    summary?: string;
    action: ReactNode;
    tunnel: boolean;
}) {
    const actionable = action !== null && action !== undefined && action !== false;
    const status = actionable ? connectionStatus(node) : "View only";
    const detailsId = useId();
    const role = deviceRole(node);
    return (
        <aside className="lab-map-details" aria-labelledby={detailsId}>
            <h3 id={detailsId} className="lab-map-aside-heading">Device details</h3>
            <div className="lab-map-device-heading">
                <DeviceIcon node={node} summary={summary} />
                <div>
                    <h4>{node.label}</h4>
                    <div className="lab-map-device-role">{role}</div>
                </div>
            </div>
            <span className="lab-map-status" data-running={status === "Running"}>
                {status === "Running" && <i aria-hidden="true" />}
                {status}
            </span>
            <dl>
                <div><dt>Location</dt><dd>{groupNames[node.group]}</dd></div>
                {networks.length > 0 && <div><dt>Network</dt><dd>{networks.join(", ")}</dd></div>}
                {tunnel && <div><dt>Private tunnel</dt><dd>WireGuard</dd></div>}
                {node.cidr && <div><dt>Subnet</dt><dd><code>{node.cidr}</code></dd></div>}
                {node.addresses.length > 0 && (
                    <div>
                        <dt>{node.addresses.length === 1 ? "Private IP" : "Private IPs"}</dt>
                        <dd className="lab-map-addresses">{node.addresses.map(address => <code key={address}>{address}</code>)}</dd>
                    </div>
                )}
                {actionable && summary && <div><dt>Connection</dt><dd>{summary}</dd></div>}
            </dl>
            {actionable ? <div className="lab-map-connection-action">{action}</div>
                : <p className="lab-map-detail-note">This device is shown for context.</p>}
        </aside>
    );
}

export function StudentLabMap({topology, getDeviceSummary, renderConnectionAction}: StudentLabMapProps) {
    const theme = useTheme();
    const headingId = useId();
    const mapHelpId = useId();
    const graph = useRef<HTMLDivElement>(null);
    const drag = useRef<{id: number; x: number; y: number} | null>(null);
    const [panning, setPanning] = useState(false);
    const [view, setView] = useState<"map" | "list">("map");
    const [selection, setSelection] = useState<string>();
    const [camera, setCamera] = useState(initialCamera);
    const [viewport, setViewport] = useState({width: 0, height: 0});
    const layout = useMemo(() => layoutLabMap(topology), [topology]);
    const cards = layout.cards;
    const selected = cards.find(card => card.node.id === selection)?.node
        ?? cards.find(card => card.node.group === "cloud" && card.node.kind === "server")?.node
        ?? cards[0]?.node;
    const hasSelection = selected !== undefined;
    const selectedLink = (edge: {source: string; target: string}) => edge.source === selected?.id || edge.target === selected?.id;
    const hasTunnel = layout.links.some(edge => edge.kind === "wireguard");
    const tunnelLabel = layout.links.find(edge => edge.label)?.label;
    const connections = selected?.kind === "server" && selected.group === "cloud" && selected.scope === "workout"
        ? renderConnectionAction?.(selected) : null;
    const linkedNetworks = [...new Set(layout.links.filter(edge => edge.kind === "network" && selectedLink(edge))
        .map(edge => edge.source === selected?.id ? edge.target : edge.source)
        .flatMap(id => cards.find(card => card.node.id === id && card.node.kind === "subnet")?.node.label ?? []))];
    const selectedSummary = selected && getDeviceSummary?.(selected);

    useEffect(() => {
        const element = graph.current;
        if (!element) return;
        const measure = () => setViewport(previous => previous.width === element.clientWidth && previous.height === element.clientHeight
            ? previous : {width: element.clientWidth, height: element.clientHeight});
        measure();
        if (typeof ResizeObserver === "undefined") {
            window.addEventListener("resize", measure);
            return () => window.removeEventListener("resize", measure);
        }
        const observer = new ResizeObserver(measure);
        observer.observe(element);
        return () => observer.disconnect();
    }, [view, hasSelection]);

    const fitScale = viewport.width && viewport.height
        ? Math.min(viewport.width / layout.width, viewport.height / layout.height, 1.24) : 1;
    const scale = fitScale * camera.zoom;
    const originX = (viewport.width - layout.width * scale) / 2 + camera.x;
    const originY = (viewport.height - layout.height * scale) / 2 + camera.y;
    const maxZoom = Math.max(3, 1.75 / fitScale);
    const zoom = (factor: number) => setCamera(previous => ({...previous, zoom: Math.max(.6, Math.min(maxZoom, previous.zoom * factor))}));
    const fit = () => setCamera(initialCamera);
    const startPan = (event: PointerEvent<HTMLDivElement>) => {
        if (event.button !== 0 || event.isPrimary === false || (event.target as Element).closest("button")) return;
        drag.current = {id: event.pointerId, x: event.clientX - camera.x, y: event.clientY - camera.y};
        event.currentTarget.setPointerCapture?.(event.pointerId);
        setPanning(true);
    };
    const movePan = (event: PointerEvent<HTMLDivElement>) => {
        const origin = drag.current;
        if (origin?.id !== event.pointerId) return;
        setCamera(previous => ({...previous, x: event.clientX - origin.x, y: event.clientY - origin.y}));
    };
    const endPan = (event: PointerEvent<HTMLDivElement>) => {
        if (drag.current?.id !== event.pointerId) return;
        drag.current = null;
        setPanning(false);
    };
    const mapKey = (event: KeyboardEvent<HTMLDivElement>) => {
        if (event.target !== event.currentTarget) return;
        if (event.key === "+" || event.key === "=") zoom(1.25);
        else if (event.key === "-") zoom(1 / 1.25);
        else if (event.key === "Home") fit();
        else if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) {
            const dx = event.key === "ArrowLeft" ? 40 : event.key === "ArrowRight" ? -40 : 0;
            const dy = event.key === "ArrowUp" ? 40 : event.key === "ArrowDown" ? -40 : 0;
            setCamera(previous => ({...previous, x: previous.x + dx, y: previous.y + dy}));
        } else return;
        event.preventDefault();
    };
    const panToFocus = (event: FocusEvent<HTMLButtonElement>) => {
        if (!graph.current || !event.currentTarget.matches(":focus-visible")) return;
        const bounds = graph.current.getBoundingClientRect();
        const card = event.currentTarget.getBoundingClientRect();
        const dx = card.left < bounds.left ? bounds.left - card.left + 12
            : card.right > bounds.right ? bounds.right - card.right - 12 : 0;
        const dy = card.top < bounds.top ? bounds.top - card.top + 12
            : card.bottom > bounds.bottom ? bounds.bottom - card.bottom - 12 : 0;
        if (dx || dy) setCamera(previous => ({...previous, x: previous.x + dx, y: previous.y + dy}));
    };
    const palette = {
        "--lab-map-paper": theme.palette.background.paper,
        "--lab-map-ink": theme.palette.text.primary,
        "--lab-map-muted": theme.palette.text.secondary,
        "--lab-map-border": theme.palette.divider,
    } as CSSProperties;

    return (
        <section className="agoge-lab-map" aria-labelledby={headingId} style={palette} data-theme={theme.palette.mode}>
            <div className="lab-map-toolbar">
                <h2 id={headingId}>Lab map</h2>
                {selected && (
                    <div className="lab-map-switch" role="group" aria-label="Lab view">
                        <button type="button" aria-pressed={view === "map"} onClick={() => setView("map")}>Map</button>
                        <button type="button" aria-pressed={view === "list"} onClick={() => setView("list")}>Device list</button>
                    </div>
                )}
            </div>
            {selected ? (
                <div className="lab-map-workspace">
                    <div className="lab-map-view">
                        {view === "map" ? <>
                            <p id={mapHelpId} className="lab-map-sr-only">
                                Select a device to inspect it. Use arrow keys to pan, plus or minus to zoom, and Home to fit the map.
                            </p>
                            <div className="lab-map-canvas" data-panning={panning} ref={graph} role="region"
                                aria-label="Interactive lab network diagram" aria-describedby={mapHelpId} tabIndex={0}
                                onKeyDown={mapKey} onPointerDown={startPan} onPointerMove={movePan} onPointerUp={endPan}
                                onPointerCancel={endPan} onLostPointerCapture={endPan}>
                                <div className="lab-map-scene" style={{width: layout.width, height: layout.height,
                                    transform: `translate(${originX}px, ${originY}px) scale(${scale})`}}>
                                    {layout.groups.map(group => (
                                        <div key={group.id} className="lab-map-zone" data-group={group.id}
                                            style={{left: group.x, top: group.y, width: group.width, height: group.height}}>
                                            <i aria-hidden="true" />{groupNames[group.id]}
                                        </div>
                                    ))}
                                    <svg className="lab-map-links" aria-hidden="true" width={layout.width} height={layout.height}>
                                        {[...layout.links].sort((a, b) => Number(selectedLink(a)) - Number(selectedLink(b))).map(edge => (
                                            <polyline key={JSON.stringify([edge.kind, edge.source, edge.target])} points={edge.points}
                                                data-kind={edge.kind} data-selected={selectedLink(edge)} />
                                        ))}
                                    </svg>
                                    {tunnelLabel && <span className="lab-map-tunnel" style={{left: tunnelLabel.x, top: tunnelLabel.y}}>WireGuard tunnel</span>}
                                    <div role="group" aria-label="Devices and networks">
                                        {cards.map(({node, x, y, width, height}) => {
                                            const summary = getDeviceSummary?.(node) || node.cidr || deviceRole(node);
                                            return (
                                                <button type="button" key={node.id} aria-label={node.label} aria-pressed={node.id === selected.id}
                                                    className="lab-map-node" data-group={node.group} data-kind={node.kind}
                                                    style={{left: x, top: y, width, height}} title={node.label}
                                                    onFocus={panToFocus} onClick={() => setSelection(node.id)}>
                                                    <DeviceIcon node={node} summary={summary} />
                                                    <span className="lab-map-node-text">
                                                        <strong>{node.label}</strong><small>{summary}</small>
                                                    </span>
                                                </button>
                                            );
                                        })}
                                    </div>
                                </div>
                                <div className="lab-map-zoom" role="group" aria-label="Map zoom">
                                    <button type="button" aria-label="Zoom out" onClick={() => zoom(1 / 1.25)} disabled={camera.zoom <= .6}>−</button>
                                    <button type="button" aria-label="Zoom in" onClick={() => zoom(1.25)} disabled={camera.zoom >= maxZoom}>+</button>
                                    <button type="button" onClick={fit}>Fit map</button>
                                </div>
                            </div>
                            <div className="lab-map-legend" aria-label="Map legend">
                                {layout.links.some(edge => edge.kind === "network") && <span><i className="lab-map-key" />Network link</span>}
                                {hasTunnel && <span><i className="lab-map-key lab-map-key-tunnel" />Private tunnel</span>}
                                <span><i className="lab-map-key lab-map-key-selected" />Selected device</span>
                            </div>
                        </> : (
                            <div className="lab-map-list" role="group" aria-label="Device list">
                                {cards.map(({node}) => {
                                    const summary = getDeviceSummary?.(node);
                                    const address = node.cidr || node.addresses.join(", ");
                                    return (
                                        <button key={node.id} type="button" className="lab-map-list-row" aria-pressed={node.id === selected.id}
                                            onClick={() => setSelection(node.id)}>
                                            <DeviceIcon node={node} summary={summary} />
                                            <span className="lab-map-node-text">
                                                <strong>{node.label}</strong>
                                                <small>{groupNames[node.group]}{address && ` · ${address}`}</small>
                                            </span>
                                            {summary && <span className="lab-map-list-access">{summary}</span>}
                                        </button>
                                    );
                                })}
                            </div>
                        )}
                    </div>
                    <DeviceDetails key={selected.id} node={selected} networks={linkedNetworks} summary={selectedSummary}
                        action={connections} tunnel={layout.links.some(edge => edge.kind === "wireguard" && selectedLink(edge))} />
                </div>
            ) : <p className="lab-map-empty">No devices are available for this workout.</p>}
        </section>
    );
}
