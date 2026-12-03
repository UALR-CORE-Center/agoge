// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, within} from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import {afterEach, beforeEach, expect, it, vi} from "vitest";
import {adminService} from "../../../services/Admin/admin.service";
import {aiUsageService} from "../../../services/Admin/ai-usage.service";
import {ProjectSettings} from "./ProjectSettings";

vi.mock("../../../services/Admin/admin.service", () => ({
    adminService: {get_project_settings: vi.fn(), update_project_settings: vi.fn()},
}));
vi.mock("../../../services/Admin/ai-usage.service", () => ({
    aiUsageService: {getReport: vi.fn()},
}));

const saved = {
    mqtt_url: "mqtts://mqtt.agoge-labs.com:8883",
    mqtt_admin_password_configured: true,
    mqtt_credential_key_configured: true,
    wireguard_port: 51820,
    ai_enabled: false,
    ai_model: "gpt-4o-mini",
    ai_api_key_configured: false,
};

const emptyUsage = {
    date_from: "2026-11-03",
    date_to: "2026-12-02",
    totals: {
        requests: 0, succeeded: 0, refused: 0, failed: 0, input_tokens: 0,
        output_tokens: 0, total_tokens: 0, requests_without_token_usage: 0,
    },
    breakdown: [],
};

beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(adminService.get_project_settings).mockResolvedValue(saved);
    vi.mocked(adminService.update_project_settings).mockResolvedValue(undefined);
    vi.mocked(aiUsageService.getReport).mockResolvedValue(emptyUsage);
});

afterEach(cleanup);

const openSettings = async (sectionName: string) => {
    render(<ProjectSettings />);
    const edit = await screen.findByRole("button", {name: `Edit ${sectionName} settings`});
    const section = screen.getByRole("form", {name: sectionName});
    fireEvent.click(edit);
    return within(section);
};

it("keeps configured secrets masked and discards edits on cancel", async () => {
    const settings = await openSettings("Digital Twin");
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
    const settings = await openSettings("Digital Twin");
    const headsetUrl = "wss://mqtt.agoge-labs.com/mqtt";
    vi.mocked(adminService.get_project_settings).mockResolvedValueOnce({...saved, mqtt_wss_url: headsetUrl});

    fireEvent.change(settings.getByLabelText("Headset WebSocket URL"), {target: {value: headsetUrl}});
    fireEvent.click(settings.getByRole("button", {name: "Save settings"}));

    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
    expect(screen.getByText(headsetUrl)).toBeInTheDocument();
    expect(adminService.update_project_settings).toHaveBeenCalledExactlyOnceWith({mqtt_wss_url: headsetUrl});
    expect(adminService.get_project_settings).toHaveBeenCalledTimes(2);
});

it("saves project-level AI settings and only displays the API key status afterward", async () => {
    const settings = await openSettings("AI Integration");
    const model = settings.getByLabelText("OpenAI model ID");
    const key = settings.getByLabelText("OpenAI API key");
    expect(model).toHaveValue(saved.ai_model);
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveValue("");

    vi.mocked(adminService.get_project_settings).mockResolvedValueOnce({
        ...saved,
        ai_enabled: true,
        ai_model: "gpt-4.1-mini",
        ai_api_key_configured: true,
    });
    fireEvent.click(settings.getByLabelText("Enable AI integration"));
    fireEvent.change(model, {target: {value: "gpt-4.1-mini"}});
    fireEvent.change(key, {target: {value: "fixture-ai-key"}});
    fireEvent.click(settings.getByRole("button", {name: "Save settings"}));

    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
    const section = within(screen.getByRole("form", {name: "AI Integration"}));
    expect(section.getByText("Enabled")).toBeInTheDocument();
    expect(section.getByText("gpt-4.1-mini")).toBeInTheDocument();
    expect(section.getByText("Configured")).toBeInTheDocument();
    expect(section.queryByText("fixture-ai-key")).toBeNull();
    expect(adminService.update_project_settings).toHaveBeenCalledExactlyOnceWith({
        ai_enabled: true,
        ai_model: "gpt-4.1-mini",
        ai_api_key: "fixture-ai-key",
    });

    fireEvent.click(section.getByRole("button", {name: "Edit AI Integration settings"}));
    expect(section.getByLabelText("OpenAI API key")).toHaveValue("");
});

it("shows project usage totals and loads the selected report period", async () => {
    const totals = {
        requests: 5, succeeded: 3, refused: 1, failed: 1, input_tokens: 550,
        output_tokens: 210, total_tokens: 760, requests_without_token_usage: 1,
    };
    vi.mocked(aiUsageService.getReport).mockResolvedValueOnce({
        ...emptyUsage,
        totals,
        breakdown: [
            {feature: "assessment_generation", model: "gpt-4.1-mini", ...totals,
                requests: 4, failed: 0, requests_without_token_usage: 0},
            {feature: "competency_chat", model: "gpt-4o-mini", ...emptyUsage.totals,
                requests: 1, failed: 1, requests_without_token_usage: 1},
        ],
    });
    render(<ProjectSettings />);
    const usage = within(await screen.findByRole("region", {name: "AI usage"}));
    const table = within(await usage.findByRole("table", {name: "AI usage by feature and model"}));

    expect(aiUsageService.getReport).toHaveBeenCalledExactlyOnceWith(30);
    expect(table.getByRole("rowheader", {name: "Assessment generation"})).toBeInTheDocument();
    expect(table.getByRole("cell", {name: "gpt-4.1-mini"})).toBeInTheDocument();
    expect(table.getByRole("cell", {name: "760"})).toBeInTheDocument();
    expect(within(table.getByRole("row", {name: /Competency chat/})).getAllByRole("cell", {name: "—"})).toHaveLength(3);
    expect(usage.getByText("3 succeeded · 1 refused · 1 failed")).toBeInTheDocument();
    expect(usage.getByText("Token counts were unavailable for 1 request.")).toBeInTheDocument();

    fireEvent.change(usage.getByRole("combobox", {name: "Report period"}), {target: {value: "7"}});
    expect(await usage.findByText("No AI requests recorded in this period.")).toBeInTheDocument();
    expect(aiUsageService.getReport).toHaveBeenLastCalledWith(7);
    expect(adminService.update_project_settings).not.toHaveBeenCalled();
});

it("allows retrying a usage report without affecting settings", async () => {
    vi.mocked(aiUsageService.getReport).mockRejectedValueOnce(new Error("Report unavailable"));
    render(<ProjectSettings />);
    const usage = within(await screen.findByRole("region", {name: "AI usage"}));
    expect(await usage.findByRole("alert")).toHaveTextContent("AI usage could not be loaded.");
    expect(screen.getByRole("button", {name: "Edit AI Integration settings"})).toBeEnabled();

    fireEvent.click(usage.getByRole("button", {name: "Refresh usage"}));
    expect(await usage.findByText("No AI requests recorded in this period.")).toBeInTheDocument();
    expect(aiUsageService.getReport).toHaveBeenCalledTimes(2);
    expect(adminService.update_project_settings).not.toHaveBeenCalled();
});
