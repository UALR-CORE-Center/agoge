// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor} from "@testing-library/react";
import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import {SpecificationEditor} from "./Editor";

const mocks = vi.hoisted(() => ({
    get: vi.fn(), publish: vi.fn(), download: vi.fn(), del: vi.fn(), getStartupScripts: vi.fn(),
    docs: vi.fn(), images: vi.fn(), machines: vi.fn(), downloadFile: vi.fn(),
}));
vi.mock("mui-modal-provider", () => ({useModal: () => ({showModal: vi.fn()})}));
vi.mock("../../../AgogeAuth/Firebase/firebaseConfig", () => ({auth: {}}));
vi.mock("../../../../services/Specification/specificationEdit.service", () => ({specificationEditService: mocks}));
vi.mock("../../../../services/Specification/specification-file", () => ({
    downloadSpecificationFile: mocks.downloadFile,
    specificationFile: (spec: object, name: string) => new File([JSON.stringify(spec)], name),
}));
vi.mock("../../../../services/Documents/docs.service", () => ({docsService: {get_list: mocks.docs}}));
vi.mock("../../../../services/Server/image.service", () => ({imageService: {list: mocks.images}}));
vi.mock("../../../../services/Server/server.service", () => ({serverService: {list_machine_types: mocks.machines}}));
vi.mock("../../../../services/Server/nested.service", () => ({nestedService: {list_catalog: vi.fn().mockResolvedValue([])}}));
vi.mock("./NetworkForm", () => ({default: () => null}));
vi.mock("./ServerForm/ServerForm", () => ({default: () => null}));
vi.mock("./AssessmentForms/AssessmentForm", () => ({default: () => null}));
vi.mock("./WebApplicationForm", () => ({default: () => null}));

const standard = () => ({
    id: "class-lab", edit_id: "draft-id", build_type: "unit", unit_type: "solo", lab_type: "solo",
    summary: {name: "Class lab", description: "Sample lab", author: "Instructor", tags: []},
    networks: [{name: "external", subnets: [{name: "default", ip_subnet: "10.0.0.0/24"},
        {name: "classroom", ip_subnet: "10.0.1.0/24"}]}],
    servers: [{name: "workstation", image: "image-workstation", metadata: {setup: "existing"},
        nics: [{network: "external", subnet_name: "classroom", internal_ip: "10.0.1.10"}]}],
    web_applications: [],
});

beforeEach(() => {
    mocks.get.mockResolvedValue(standard());
    mocks.publish.mockResolvedValue({id: "class-lab"});
    mocks.download.mockResolvedValue({filename: "class-lab.json", spec: {summary: {name: ""}}});
    mocks.del.mockResolvedValue(undefined);
    mocks.docs.mockResolvedValue({docs: []});
    mocks.images.mockResolvedValue([]);
    mocks.machines.mockResolvedValue([]);
    mocks.getStartupScripts.mockResolvedValue([]);
});

afterEach(() => {
    cleanup();
    vi.resetAllMocks();
});

const mount = () => {
    const onClose = vi.fn();
    const onSaved = vi.fn();
    render(<SpecificationEditor editId="draft-id" onSaved={onSaved} onClose={onClose} />);
    return {onClose, onSaved};
};

describe("unified lab specification form", () => {
    it("renders all cloud sections and saves a name edit without rewriting the topology", async () => {
        const {onSaved} = mount();
        fireEvent.change(await screen.findByDisplayValue("Class lab"), {target: {value: "Renamed lab"}});
        for (const section of ["Lab Summary", "Networks", "Servers", "Web Applications", "Assessment"]) {
            expect(screen.getByRole("heading", {name: section})).toBeTruthy();
        }
        fireEvent.click(screen.getByRole("button", {name: "Save specification"}));
        await waitFor(() => expect(onSaved).toHaveBeenCalledWith({id: "class-lab"}));
        expect(mocks.publish).toHaveBeenCalledTimes(1);
        const [, draft] = mocks.publish.mock.calls[0];
        expect(draft.summary.name).toBe("Renamed lab");
        expect(draft.networks).toBeUndefined();
        expect(draft.servers).toBeUndefined();
    }, 15000);

    it("downloads invalid unsaved changes while blocking publish", async () => {
        mount();
        fireEvent.change(await screen.findByDisplayValue("Class lab"), {target: {value: ""}});
        fireEvent.click(screen.getByRole("button", {name: "Save specification"}));
        expect((await screen.findByRole("alert")).textContent).toMatch(/Correct the fields in Lab Summary/);
        expect(mocks.publish).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", {name: "Download specification"}));
        await waitFor(() => expect(mocks.downloadFile).toHaveBeenCalled());
        expect(mocks.download).toHaveBeenCalledWith("draft-id", expect.objectContaining({summary: expect.objectContaining({name: ""})}));
    }, 15000);

    it("saves reviewed HTTP checks while retaining existing assessment questions and script", async () => {
        const prior = {
            questions: [{type: "input", question: "What did you observe?", answer: "The check passed."}],
            assessment_script: {script: "evaluate.sh", server: "workstation", script_language: "bash", operating_system: "linux"},
            checks: [{id: "health", kind: "http_response", title: "Health check", instructions: "Start the service.",
                server: "workstation", port: 8080, path: "/health", expected_status: 200}],
        };
        mocks.get.mockResolvedValue({...standard(), assessment: prior});
        mount();
        fireEvent.change(await screen.findByRole("textbox", {name: "HTTP path"}), {target: {value: "/ready"}});
        fireEvent.click(screen.getByRole("button", {name: "Save specification"}));
        await waitFor(() => expect(mocks.publish).toHaveBeenCalledWith("draft-id", expect.objectContaining({
            assessment: {...prior, checks: [{...prior.checks[0], path: "/ready"}]},
        })));
    }, 15000);

    it("keeps a Digital Twin Only draft separate from cloud topology and discards only on confirmation", async () => {
        mocks.get.mockResolvedValue({...standard(), lab_type: "digital_twin", networks: null, servers: null});
        const {onClose} = mount();
        expect(await screen.findByText("Digital Twin Only")).toBeTruthy();
        expect(screen.queryByRole("heading", {name: "Networks"})).toBeNull();
        expect(mocks.images).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", {name: "Cancel"}));
        expect(mocks.del).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", {name: "Discard changes"}));
        await waitFor(() => expect(onClose).toHaveBeenCalled());
        expect(mocks.del).toHaveBeenCalledWith("draft-id");
    }, 15000);
});
