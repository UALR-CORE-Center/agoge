// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {MemoryRouter} from "react-router-dom";
import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import {URL_TEACHER_CONNECTED_LABS} from "../../../router/urls";
import {DigitalTwinSession} from "../../../services/DigitalTwin/digital-twin.service";
import ConnectedLabs from "./ConnectedLabs";

const {service, copy} = vi.hoisted(() => ({
    service: {list: vi.fn(), create: vi.fn(), end: vi.fn(), publisher: vi.fn(), retry: vi.fn()},
    copy: vi.fn(),
}));
vi.mock("../../../services/DigitalTwin/digital-twin.service", () => ({digitalTwinService: service}));
vi.mock("../../../hooks/useClipboard", () => ({useClipboard: () => ({copy})}));

const session: DigitalTwinSession = {
    id: "twin-01", name: "Factory twin", unit_id: null, connection_id: "14021", status: "active",
    expires_at: new Date(Date.now() + 3600000).toISOString(), viewer_emails: ["student@example.edu"],
    broker_url: "mqtts://mqtt.example.edu:8883", topic_root: "agoge/twins/site/twin-01",
};

const renderPage = (search = "", state?: {digitalTwinName: string}) => render(
    <MemoryRouter initialEntries={[{pathname: URL_TEACHER_CONNECTED_LABS, search, state}]}><ConnectedLabs /></MemoryRouter>,
);

beforeEach(() => {
    service.list.mockResolvedValue({enabled: true, sessions: []});
});

afterEach(() => {
    cleanup();
    vi.resetAllMocks();
});

describe("instructor digital twin sessions", () => {
    it("starts a Digital Twin Only session and shows the instructor a shareable connection ID", async () => {
        service.create.mockResolvedValue(session);
        renderPage();
        fireEvent.click(await screen.findByRole("button", {name: "Start digital twin"}));
        fireEvent.change(screen.getByRole("textbox", {name: "Session name"}), {target: {value: "Factory twin"}});
        fireEvent.change(screen.getByRole("textbox", {name: "Viewer emails"}), {target: {value: "student@example.edu"}});
        fireEvent.click(screen.getByRole("button", {name: "Start session"}));

        expect(await screen.findByText("14021")).toBeTruthy();
        expect(service.create).toHaveBeenCalledWith({name: "Factory twin", duration_hours: 2,
            viewer_emails: ["student@example.edu"], request_id: expect.stringMatching(/^[a-f0-9]{32}$/)});
        fireEvent.click(screen.getByRole("button", {name: "Copy Lab Connection ID"}));
        expect(copy).toHaveBeenCalledWith("14021");
    });

    it("opens standalone session settings with the catalog specification name", async () => {
        renderPage("", {digitalTwinName: "Catalog twin"});
        const setup = await screen.findByRole("dialog", {name: "Start Digital Twin Only session"});
        expect(within(setup).getByDisplayValue("Catalog twin")).toBeTruthy();
        expect(service.create).not.toHaveBeenCalled();
    });

    it("uses the existing cloud lab ID to enable a digital twin and retains the gateway number returned by Agoge", async () => {
        service.create.mockResolvedValue({...session, unit_id: "cloud-01", connection_id: "12532"});
        renderPage("?unit=cloud-01");
        fireEvent.click(await screen.findByRole("button", {name: "Enable digital twin"}));
        fireEvent.change(screen.getByRole("textbox", {name: "Session name"}), {target: {value: "Factory twin"}});
        fireEvent.click(screen.getByRole("button", {name: "Start session"}));

        expect(await screen.findByText("12532")).toBeTruthy();
        expect(service.create).toHaveBeenCalledWith(expect.objectContaining({unit_id: "cloud-01"}));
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
});
