// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, within} from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import {afterEach, beforeEach, expect, it, vi} from "vitest";
import {adminService} from "../../../services/Admin/admin.service";
import {ProjectSettings} from "./ProjectSettings";

vi.mock("../../../services/Admin/admin.service", () => ({
    adminService: {get_project_settings: vi.fn(), update_project_settings: vi.fn()},
}));

const saved = {
    mqtt_url: "mqtts://mqtt.agoge-labs.com:8883",
    mqtt_admin_password_configured: true,
    mqtt_credential_key_configured: true,
    wireguard_port: 51820,
};

beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(adminService.get_project_settings).mockResolvedValue(saved);
    vi.mocked(adminService.update_project_settings).mockResolvedValue(undefined);
});

afterEach(cleanup);

const openDigitalTwinSettings = async () => {
    render(<ProjectSettings />);
    const edit = await screen.findByRole("button", {name: "Edit Digital Twin settings"});
    const section = screen.getByRole("form", {name: "Digital Twin"});
    fireEvent.click(edit);
    return within(section);
};

it("keeps configured secrets masked and discards edits on cancel", async () => {
    const settings = await openDigitalTwinSettings();
    const password = settings.getByLabelText("Broker management password");
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveValue("");
    expect(settings.getByLabelText("Session credential key")).toHaveValue("");
    expect(screen.queryByText(/mqtt_admin_password/)).toBeNull();

    fireEvent.change(settings.getByLabelText("MQTT broker URL"), {target: {value: "mqtts://other.agoge-labs.com:8883"}});
    fireEvent.change(password, {target: {value: "unsaved secret"}});
    fireEvent.click(settings.getByRole("button", {name: "Cancel"}));

    expect(settings.getByText(saved.mqtt_url)).toBeInTheDocument();
    expect(settings.getAllByText("Configured")).toHaveLength(2);
    expect(adminService.update_project_settings).not.toHaveBeenCalled();
});

it("submits only changed values and displays the refreshed settings", async () => {
    const settings = await openDigitalTwinSettings();
    const headsetUrl = "wss://mqtt.agoge-labs.com/mqtt";
    vi.mocked(adminService.get_project_settings).mockResolvedValueOnce({...saved, mqtt_wss_url: headsetUrl});

    fireEvent.change(settings.getByLabelText("Headset WebSocket URL"), {target: {value: headsetUrl}});
    fireEvent.click(settings.getByRole("button", {name: "Save settings"}));

    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
    expect(screen.getByText(headsetUrl)).toBeInTheDocument();
    expect(adminService.update_project_settings).toHaveBeenCalledExactlyOnceWith({mqtt_wss_url: headsetUrl});
    expect(adminService.get_project_settings).toHaveBeenCalledTimes(2);
});
