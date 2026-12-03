// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {useState} from "react";
import {afterEach, describe, expect, it, vi} from "vitest";
import type {AssessmentHttpCheck} from "../../../../../services/Specification/specificationEdit.model";
import GeneratedAssessmentChecks from "./GeneratedAssessmentChecks";

const service = vi.hoisted(() => ({generate: vi.fn(), listTestWorkouts: vi.fn(), test: vi.fn()}));
vi.mock("../../../../../services/Specification/assessmentChecks.service", () => ({assessmentChecksService: service}));

const check: AssessmentHttpCheck = {id: "health", kind: "http_response", title: "Application health", instructions: "Run the application.",
    server: "workstation", port: 8080, path: "/health", expected_status: 200};
const servers = [{name: "workstation", image: "image-workstation", os: "Ubuntu"}];

function EditorHarness() {
    const [checks, setChecks] = useState<AssessmentHttpCheck[]>([]);
    return <GeneratedAssessmentChecks editId="edit123" servers={servers} checks={checks} onChange={setChecks} disabled={false} />;
}

afterEach(() => {
    cleanup();
    vi.resetAllMocks();
});

describe("Generated HTTP assessment checks", () => {
    it("requires explicit provider consent, tests a reviewed draft on an eligible workout and keeps edits untested", async () => {
        service.generate.mockResolvedValue(check);
        service.listTestWorkouts.mockResolvedValue([
            {id: "wrong", name: "Other test lab", servers: ["other"]},
            {id: "approved", name: "Assessment test lab", servers: ["workstation"]},
        ]);
        service.test.mockResolvedValue({status: "passed", observation: {status_code: 200}, message: "The check matched."});
        render(<EditorHarness />);
        fireEvent.mouseDown(screen.getByRole("combobox", {name: "Target server"}));
        fireEvent.click(await screen.findByRole("option", {name: "workstation"}));
        fireEvent.change(screen.getByRole("textbox", {name: "Learning objective"}), {target: {value: "Check the health endpoint."}});
        const generate = screen.getByRole<HTMLButtonElement>("button", {name: "Generate draft"});
        expect(generate.disabled).toBe(true);
        expect(screen.getByText("image-workstation · Ubuntu")).toBeTruthy();
        fireEvent.click(screen.getByRole("checkbox", {name: /send this objective/i}));
        fireEvent.click(generate);
        expect(await screen.findByText("Review generated draft")).toBeTruthy();
        expect(service.generate).toHaveBeenCalledWith("edit123", {server: "workstation", image: "image-workstation", objective: "Check the health endpoint."});
        expect(service.listTestWorkouts).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole("button", {name: "Test check"}));
        const modal = within(screen.getByRole("dialog", {name: "Test HTTP response check"}));
        expect(await modal.findByText("Assessment test lab")).toBeTruthy();
        expect(modal.queryByText("Other test lab")).toBeNull();
        fireEvent.click(modal.getByRole("button", {name: "Run test"}));
        expect(await modal.findByText("Observed HTTP 200. Expected HTTP 200.")).toBeTruthy();
        expect(service.test).toHaveBeenCalledWith("edit123", "approved", check);
        fireEvent.click(modal.getByRole("button", {name: "Done"}));
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
        expect(screen.getByText("Test passed")).toBeTruthy();
        fireEvent.change(screen.getByRole("textbox", {name: "HTTP path"}), {target: {value: "/ready"}});
        expect(screen.getByText("Untested changes")).toBeTruthy();
        fireEvent.click(screen.getByRole("button", {name: "Add reviewed check"}));
        expect(screen.queryByText("Review generated draft")).toBeNull();
        expect(screen.getByDisplayValue("/ready")).toBeTruthy();
    }, 10000);

    it("offers instructions when there are no eligible test workouts", async () => {
        service.listTestWorkouts.mockResolvedValue([]);
        render(<GeneratedAssessmentChecks editId="edit123" servers={servers} checks={[check]} onChange={vi.fn()} disabled={false} />);
        fireEvent.click(screen.getByRole("button", {name: "Test check"}));
        expect(await screen.findByText("Build as assessment test")).toBeTruthy();
        const run = screen.getByRole<HTMLButtonElement>("button", {name: "Run test"});
        expect(run.disabled).toBe(true);
        expect(service.test).not.toHaveBeenCalled();
    });
});
