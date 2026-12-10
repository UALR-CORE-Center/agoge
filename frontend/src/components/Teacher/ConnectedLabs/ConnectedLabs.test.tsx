// @vitest-environment jsdom
// @vitest-environment-options {"url":"https://app.agoge-labs.com/ualr/teacher/connected-labs"}
import {cleanup, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {MemoryRouter} from "react-router-dom";
import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import {URL_TEACHER_CONNECTED_LABS} from "../../../router/urls";
import {DigitalTwinConnectionStatus, DigitalTwinSession} from "../../../services/DigitalTwin/digital-twin.service";
import ConnectedLabs from "./ConnectedLabs";
import UnitDigitalTwin from "../Unit/UnitDigitalTwin";

const {service, copy} = vi.hoisted(() => ({
    service: {list: vi.fn(), listPhysicalLabs: vi.fn(), create: vi.fn(), end: vi.fn(),
        publisher: vi.fn(), retry: vi.fn(), monitor: vi.fn(), getBrokerStatus: vi.fn(), startBroker: vi.fn()},
    copy: vi.fn(),
}));
vi.mock("../../../services/DigitalTwin/digital-twin.service", () => ({digitalTwinService: service}));
vi.mock("../../../hooks/useClipboard", () => ({useClipboard: () => ({copy})}));

const session: DigitalTwinSession = {
    id: "twin-01", name: "Factory twin", unit_id: null, connection_id: "14021", status: "active",
    expires_at: new Date(Date.now() + 3600000).toISOString(), viewer_emails: [],
    broker_url: "mqtts://mqtt.example.edu:8883", topic_root: "agoge/twins/site/twin-01",
};

const physicalLab = {id: "factory-lab", name: "Factory Lab", mqtt_topic_id: "94021"};
const physicalSession = {
    ...session, connection_id: physicalLab.mqtt_topic_id, physical_lab_id: physicalLab.id, physical_lab_name: physicalLab.name,
};

const renderPage = (search = "", state?: {digitalTwinName?: string; physicalLabId?: string}) => render(
    <MemoryRouter initialEntries={[{pathname: URL_TEACHER_CONNECTED_LABS, search, state}]}><ConnectedLabs /></MemoryRouter>,
);

beforeEach(() => {
    service.list.mockResolvedValue({enabled: true, sessions: []});
    service.listPhysicalLabs.mockResolvedValue([physicalLab]);
    service.getBrokerStatus.mockResolvedValue({power: null});
});

afterEach(() => {
    cleanup();
    vi.resetAllMocks();
});

describe("instructor digital twin sessions", () => {
    it("shows managed MQTT power and starts the server before any session exists", async () => {
        const ready = {vm_status: "RUNNING", broker_ready: true};
        service.getBrokerStatus.mockResolvedValueOnce({power: {vm_status: "TERMINATED", broker_ready: false}})
            .mockResolvedValue({power: ready});
        service.startBroker.mockResolvedValue(ready);
        renderPage();

        const server = within(await screen.findByRole("region", {name: "Shared MQTT server"}));
        expect(server.getByRole("status").textContent).toBe("Stopped");
        expect(service.startBroker).not.toHaveBeenCalled();
        fireEvent.click(server.getByRole("button", {name: "Start MQTT server"}));
        await waitFor(() => expect(server.getByRole("status").textContent).toBe("Ready"));
        expect(service.startBroker).toHaveBeenCalledTimes(1);
        expect(service.create).not.toHaveBeenCalled();
        expect(server.queryByRole("button", {name: "Start MQTT server"})).toBeNull();
    });

    it("starts a Digital Twin Only session for a physical lab using its fixed MQTT topic ID", async () => {
        service.create.mockResolvedValue(physicalSession);
        renderPage();
        fireEvent.click(await screen.findByRole("button", {name: "Start digital twin"}));
        fireEvent.change(screen.getByRole("textbox", {name: "Session name"}), {target: {value: "Factory twin"}});
        expect(screen.queryByRole("textbox", {name: "Viewer emails"})).toBeNull();
        const startButton = screen.getByRole<HTMLButtonElement>("button", {name: "Start session"});
        expect(startButton.disabled).toBe(true);
        await screen.findByRole("option", {name: "Factory Lab · 94021"});
        fireEvent.change(screen.getByRole("combobox", {name: "Physical lab"}), {target: {value: physicalLab.id}});
        expect(screen.getByText(/enter this lab’s MQTT topic ID/)).toBeTruthy();
        fireEvent.click(startButton);

        expect(await screen.findByText(physicalLab.mqtt_topic_id)).toBeTruthy();
        expect(service.create).toHaveBeenCalledWith({name: "Factory twin", duration_hours: 2,
            physical_lab_id: physicalLab.id,
            request_id: expect.stringMatching(/^[a-f0-9]{32}$/)});
        expect(screen.queryByRole("button", {name: "Configure publisher"})).toBeNull();
        fireEvent.click(screen.getByRole("button", {name: "Copy Lab Connection ID"}));
        expect(copy).toHaveBeenCalledWith(physicalLab.mqtt_topic_id);
        const joinUrl = "https://app.agoge-labs.com/ualr/digital-twins/join/";
        expect(screen.getByRole("link", {name: joinUrl}).getAttribute("href")).toBe(joinUrl);
        expect(screen.getByText(/join without signing in/)).toBeTruthy();
        fireEvent.click(screen.getByRole("button", {name: "Copy headset instructions"}));
        expect(copy).toHaveBeenCalledWith(expect.stringContaining(
            `${joinUrl} in your VR headset browser, enter ${physicalLab.mqtt_topic_id}`,
        ));
    });

    it("shows only the active twin's headset instructions on the instructor's cloud lab page", async () => {
        service.list.mockResolvedValue({enabled: true, sessions: [
            {...session, unit_id: "other-unit", connection_id: "23456"},
            {...session, unit_id: "cloud-01", connection_id: "34567", status: "provisioning"},
            {...session, unit_id: "cloud-01"},
        ]});
        render(<MemoryRouter><UnitDigitalTwin unitId="cloud-01" /></MemoryRouter>);
        expect(await screen.findByText("14021")).toBeTruthy();
        expect(screen.queryByText("23456")).toBeNull();
        expect(screen.queryByText("34567")).toBeNull();
        expect(screen.getByRole("link", {name: "Manage digital twin"}).getAttribute("href")).toContain("unit=cloud-01");
    });

    it("hides expired headset instructions even if other labs still accept the code", async () => {
        const expired = {...session, expires_at: new Date(Date.now() - 1000).toISOString(), unit_id: "cloud-01"};
        service.list.mockResolvedValue({enabled: true, sessions: [expired]});
        renderPage("?unit=cloud-01");
        expect(await screen.findByText("Expired")).toBeTruthy();
        expect(screen.queryByText(session.connection_id)).toBeNull();
        expect(screen.queryByRole("button", {name: "Copy headset instructions"})).toBeNull();
    });

    it("opens standalone session settings with the catalog specification name", async () => {
        service.listPhysicalLabs.mockResolvedValue([]);
        renderPage("", {digitalTwinName: "Catalog twin"});
        const setup = await screen.findByRole("dialog", {name: "Start Digital Twin Only session"});
        expect(within(setup).getByDisplayValue("Catalog twin")).toBeTruthy();
        expect(await within(setup).findByText(/authorize this site/)).toBeTruthy();
        expect(within(setup).getByRole<HTMLButtonElement>("button", {name: "Start session"}).disabled).toBe(true);
        expect(service.create).not.toHaveBeenCalled();
    });

    it("preselects the cloud lab’s physical lab and displays the physical topic ID for headsets", async () => {
        service.create.mockResolvedValue({...physicalSession, unit_id: "cloud-01"});
        renderPage("?unit=cloud-01", {physicalLabId: physicalLab.id});
        fireEvent.click(await screen.findByRole("button", {name: "Enable digital twin"}));
        fireEvent.change(screen.getByRole("textbox", {name: "Session name"}), {target: {value: "Factory twin"}});
        await waitFor(() => expect(screen.getByRole<HTMLSelectElement>("combobox", {name: "Physical lab"}).value).toBe(physicalLab.id));
        fireEvent.click(screen.getByRole("button", {name: "Start session"}));

        expect(await screen.findByText(physicalLab.mqtt_topic_id)).toBeTruthy();
        expect(service.create).toHaveBeenCalledWith(expect.objectContaining({
            unit_id: "cloud-01", physical_lab_id: physicalLab.id,
        }));
    });

    it("requests credentials only when configuring the publisher and ends the selected session", async () => {
        service.list.mockResolvedValue({enabled: true, sessions: [session]});
        service.publisher.mockResolvedValue({...session, username: "publisher-twin-01", password: "example-password"});
        service.end.mockResolvedValue(undefined);
        renderPage();

        const configure = await screen.findByRole("button", {name: "Configure publisher"});
        expect(service.publisher).not.toHaveBeenCalled();
        fireEvent.click(configure);
        const settings = await screen.findByRole("dialog", {name: "MQTT publisher settings"});
        expect(within(settings).getByDisplayValue(session.topic_root)).toBeTruthy();
        expect(service.publisher).toHaveBeenCalledWith(session.id);
        fireEvent.click(within(settings).getByRole("button", {name: "Done"}));

        fireEvent.click(screen.getByRole("button", {name: "End digital twin"}));
        fireEvent.click(screen.getByRole("button", {name: "End session"}));
        await waitFor(() => expect(screen.queryByText(session.connection_id)).toBeNull());
        expect(service.end).toHaveBeenCalledWith(session.id);
    });

    it("checks broker connections on request and displays headset receipts independently of the connection count", async () => {
        const cloudSession = {...session, unit_id: "cloud-01"};
        const receipt = new Date(Date.now() - 5000).toISOString();
        const monitorStatus: DigitalTwinConnectionStatus = {
            broker_status: "reachable", telemetry_status: "available", checked_at: new Date().toISOString(),
            publisher_connected: true, headset_count: 2, last_published_at: receipt, last_received_at: receipt,
            headsets: [{client_id: "headset-01", status: "receiving", last_reported_at: new Date().toISOString(), last_received_at: receipt}],
        };
        service.list.mockResolvedValue({enabled: true, sessions: [cloudSession]});
        service.monitor.mockResolvedValueOnce(monitorStatus).mockRejectedValueOnce(new Error("Broker check failed"));
        renderPage("?unit=cloud-01");

        const openMonitor = await screen.findByRole("button", {name: "Monitor connections"});
        expect(service.monitor).not.toHaveBeenCalled();
        fireEvent.click(openMonitor);
        const monitor = within(screen.getByRole("region", {name: "Connection monitor"}));
        await monitor.findByText("Connected");
        expect(service.monitor).toHaveBeenCalledWith(cloudSession.id);
        expect(monitor.getByText("Connected headsets").nextElementSibling?.textContent).toBe("2");
        const receiptRow = within(monitor.getByRole("row", {name: /headset-01/}));
        expect(receiptRow.getByText("Recent receipt")).toBeTruthy();
        expect(receiptRow.getByText(new Date(receipt).toLocaleString())).toBeTruthy();

        fireEvent.click(monitor.getByRole("button", {name: "Refresh monitor"}));
        expect((await monitor.findByRole("alert")).textContent).toContain("Showing the last successful check.");
        fireEvent.click(screen.getByRole("button", {name: "Hide connection monitor"}));
        expect(screen.queryByRole("region", {name: "Connection monitor"})).toBeNull();
    });

    it("shows a count as unavailable when the broker cannot report its connections", async () => {
        service.list.mockResolvedValue({enabled: true, sessions: [session]});
        service.monitor.mockResolvedValue({
            broker_status: "unavailable", telemetry_status: "unavailable", checked_at: new Date().toISOString(),
            publisher_connected: null, headset_count: null, last_published_at: null, last_received_at: null, headsets: [],
        } satisfies DigitalTwinConnectionStatus);
        renderPage();
        fireEvent.click(await screen.findByRole("button", {name: "Monitor connections"}));

        const countLabel = await screen.findByText("Connected headsets");
        expect(countLabel.nextElementSibling?.textContent).toBe("Unavailable");
        expect(screen.getByText("Lab publisher").nextElementSibling?.textContent).toBe("Unknown");
    });
});
