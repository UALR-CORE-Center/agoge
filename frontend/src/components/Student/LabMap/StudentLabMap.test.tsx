// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, within} from "@testing-library/react";
import {afterEach, describe, expect, it, vi} from "vitest";
import type {WorkoutTopology, WorkoutTopologyNode} from "../../../services/Workout/workout.model";
import {StudentLabMap} from "./StudentLabMap";
import {layoutLabMap} from "./labMapLayout";

const windows: WorkoutTopologyNode = {id: "windows", label: "Windows workstation", kind: "server", group: "cloud",
    scope: "workout", state: "running", addresses: ["10.20.0.12"]};
const subnet: WorkoutTopologyNode = {id: "local", label: "Student subnet", kind: "subnet", group: "cloud",
    scope: "workout", cidr: "10.20.0.0/24", addresses: []};
const remote: WorkoutTopologyNode = {id: "remote", label: "Factory network", kind: "subnet", group: "physical",
    scope: "shared", cidr: "192.168.0.0/24", addresses: []};
const topology: WorkoutTopology = {nodes: [windows, subnet, remote], edges: [
    {source: windows.id, target: subnet.id, kind: "network"},
    {source: subnet.id, target: remote.id, kind: "wireguard"},
]};

afterEach(cleanup);

const details = () => within(screen.getByRole("complementary", {name: "Device details"}));

describe("StudentLabMap", () => {
    it("shows the lab groups, selected device details and its supplied connection control", () => {
        const connect = vi.fn();
        const getDeviceSummary = (node: WorkoutTopologyNode) => node.id === windows.id ? "RDP desktop" : undefined;
        render(<StudentLabMap topology={topology} getDeviceSummary={getDeviceSummary}
            renderConnectionAction={node => node.id === windows.id ? <button onClick={connect}>Open desktop</button> : null} />);

        expect(screen.getByText("WireGuard tunnel")).toBeTruthy();
        expect(screen.getByRole("button", {name: "Windows workstation"}).getAttribute("aria-pressed")).toBe("true");
        expect(details().getByText("10.20.0.12")).toBeTruthy();
        expect(details().getByText("Student subnet")).toBeTruthy();
        expect(details().getByText("Running")).toBeTruthy();
        fireEvent.click(details().getByRole("button", {name: "Open desktop"}));
        expect(connect).toHaveBeenCalledOnce();
    });

    it("preserves the selection across views and limits remote topology to inspection", () => {
        const action = vi.fn(() => <button>Open desktop</button>);
        render(<StudentLabMap topology={topology} renderConnectionAction={action} />);
        action.mockClear();

        fireEvent.click(screen.getByRole("button", {name: "Factory network"}));
        expect(details().getByText("192.168.0.0/24")).toBeTruthy();
        expect(details().getByText("View only")).toBeTruthy();
        expect(details().queryByRole("button")).toBeNull();
        expect(action).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole("button", {name: "Device list"}));
        const list = within(screen.getByRole("group", {name: "Device list"}));
        expect(list.getByRole("button", {name: /Factory network/}).getAttribute("aria-pressed")).toBe("true");
        fireEvent.click(list.getByRole("button", {name: /Student subnet/}));
        expect(details().getByText("10.20.0.0/24")).toBeTruthy();
        fireEvent.click(screen.getByRole("button", {name: "Map"}));
        expect(screen.getByRole("button", {name: "Student subnet"}).getAttribute("aria-pressed")).toBe("true");
    });

    it("zooms, pans with the keyboard and resets to fit", () => {
        const {container} = render(<StudentLabMap topology={topology} />);
        const scene = container.querySelector<HTMLElement>(".lab-map-scene")!;
        const initial = scene.style.transform;
        fireEvent.click(screen.getByRole("button", {name: "Zoom in"}));
        expect(scene.style.transform).not.toBe(initial);
        fireEvent.click(screen.getByRole("button", {name: "Fit map"}));
        expect(scene.style.transform).toBe(initial);
        const viewport = screen.getByRole("region", {name: "Interactive lab network diagram"});
        fireEvent.keyDown(viewport, {key: "ArrowLeft"});
        expect(scene.style.transform).not.toBe(initial);
        fireEvent.keyDown(viewport, {key: "Home"});
        expect(scene.style.transform).toBe(initial);
    });
});

describe("layoutLabMap", () => {
    it("lays out arbitrary-size workouts without overlapping cards or rendering links to absent nodes", () => {
        const nodes = Array.from({length: 37}, (_, index) => ({...windows, id: `vm-${index}`}));
        const {cards, groups, height, links} = layoutLabMap({nodes: [...nodes, subnet], edges: [
            {source: "vm-0", target: subnet.id, kind: "network"},
            {source: subnet.id, target: "vm-0", kind: "network"},
            {source: "vm-0", target: "hidden", kind: "network"},
        ]});
        expect(cards).toHaveLength(38);
        expect(groups).toHaveLength(1);
        expect(links).toHaveLength(1);
        expect(height).toBeGreaterThan(490);
        expect(cards.every((card, index) => cards.slice(index + 1).every(other => (
            card.x + card.width <= other.x || other.x + other.width <= card.x ||
            card.y + card.height <= other.y || other.y + other.height <= card.y
        )))).toBe(true);
    });
});
