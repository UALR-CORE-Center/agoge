// @vitest-environment jsdom
import {cleanup, render, screen, waitFor} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";

import {downloadSpecificationFile} from "../../../../services/Specification/specification-file";
import FileUploadDialog from "./FileUploadDialog";

const {validateUpload, upload} = vi.hoisted(() => ({
    validateUpload: vi.fn(),
    upload: vi.fn(),
}));

vi.mock("../../../../services/Specification/specification.service", () => ({
    specificationService: {validateUpload, upload},
}));

vi.mock("../../../../services/Specification/specification-file", async importOriginal => ({
    ...await importOriginal<typeof import("../../../../services/Specification/specification-file")>(),
    downloadSpecificationFile: vi.fn(),
}));

const valid = {valid: true, errors: [], missing_resources: []};
const missing = {path: "servers[0].image", message: "Image is unavailable"};
const sourceFile = new File(['{"summary":{"name":"Practice lab"}}'], "practice-lab.json", {type: "application/json"});
const getFileInput = () => screen.getByLabelText("Lab specification file");
const button = (name: string) => screen.getByRole("button", {name}) as HTMLButtonElement;
const textOf = (file: File) => new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = reject;
    reader.readAsText(file);
});

describe("lab specification file dialog", () => {
    beforeEach(() => {
        vi.resetAllMocks();
        upload.mockResolvedValue({id: "lab"});
    });
    afterEach(cleanup);

    it("validates first and saves only when the instructor requests it", async () => {
        validateUpload.mockResolvedValueOnce(valid);
        const onSaved = vi.fn();
        const onClose = vi.fn();
        const user = userEvent.setup();
        render(<FileUploadDialog open onClose={onClose} onSaved={onSaved} />);

        await user.upload(getFileInput(), sourceFile);
        expect(button("Save specification").disabled).toBe(true);
        await user.click(button("Validate"));
        await screen.findByText("Validation passed.");

        expect(validateUpload).toHaveBeenCalledWith(sourceFile, undefined, false);
        expect(upload).not.toHaveBeenCalled();
        await user.click(button("Save specification"));
        await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
        expect(upload).toHaveBeenCalledWith(sourceFile, undefined, undefined);
        expect(onClose).toHaveBeenCalledOnce();
    });

    it("previews missing-reference cleanup and saves the exact reviewed file", async () => {
        const cleaned = {summary: {name: "Practice lab"}, servers: []};
        validateUpload.mockResolvedValueOnce({...valid, valid: false, missing_resources: [missing]});
        validateUpload.mockResolvedValueOnce({...valid, normalized_spec: cleaned, removed_resources: [missing]});
        const user = userEvent.setup();
        render(<FileUploadDialog open initialFile={sourceFile} />);

        await user.click(button("Validate"));
        await screen.findByText("Missing resources");
        expect(button("Save specification").disabled).toBe(true);
        expect(upload).not.toHaveBeenCalled();

        await user.click(button("Preview removing missing references"));
        await screen.findByText("References removed in preview");
        expect(validateUpload).toHaveBeenLastCalledWith(sourceFile, undefined, true);
        expect(upload).not.toHaveBeenCalled();

        await user.click(button("Download cleaned JSON"));
        const downloaded = vi.mocked(downloadSpecificationFile).mock.calls[0][0];
        expect(downloaded.name).toBe("practice-lab-cleaned.json");
        expect(JSON.parse(await textOf(downloaded))).toEqual(cleaned);
        await user.click(button("Save specification"));
        const saved = upload.mock.calls[0][0] as File;
        expect(await textOf(saved)).toBe(await textOf(downloaded));
    });

    it("shows remaining validation errors and lets the instructor choose a corrected file", async () => {
        validateUpload.mockResolvedValueOnce({
            ...valid, valid: false, errors: [{path: "summary.name", message: "A lab name is required"}],
        });
        validateUpload.mockResolvedValueOnce(valid);
        const user = userEvent.setup();
        render(<FileUploadDialog open initialFile={sourceFile} />);

        await user.click(button("Validate"));
        await screen.findByText("A lab name is required");
        expect(screen.getByText("summary.name")).toBeTruthy();
        expect(button("Save specification").disabled).toBe(true);

        const corrected = new File(['{"summary":{"name":"Updated lab"}}'], "updated-lab.json", {type: "application/json"});
        await user.upload(getFileInput(), corrected);
        expect(screen.queryByText("A lab name is required")).toBeNull();
        await user.click(button("Validate"));
        await screen.findByText("Validation passed.");
        expect(validateUpload).toHaveBeenLastCalledWith(corrected, undefined, false);
    });

    it("checks an existing spec without publishing it from the validation-only dialog", async () => {
        validateUpload.mockResolvedValueOnce(valid);
        const user = userEvent.setup();
        render(<FileUploadDialog open initialFile={sourceFile} validateOnly />);
        await user.click(button("Validate"));
        await screen.findByText("Validation passed.");

        expect(screen.queryByRole("button", {name: /Save/})).toBeNull();
        expect(upload).not.toHaveBeenCalled();
    });

    it("passes the replacement ID and reviewed revision to the upload API", async () => {
        validateUpload.mockResolvedValueOnce({...valid, replace_revision: "revision-1"});
        const user = userEvent.setup();
        render(<FileUploadDialog open initialFile={sourceFile} target={{id: "lab#101", name: "Practice lab"}} />);

        await user.click(button("Validate"));
        await screen.findByText("Validation passed.");
        await user.click(button("Save replacement"));

        expect(validateUpload).toHaveBeenCalledWith(sourceFile, "lab#101", false);
        expect(upload).toHaveBeenCalledWith(sourceFile, "lab#101", "revision-1");
    });

    it("requires reopening the replacement dialog when the catalog changes during review", async () => {
        validateUpload
            .mockResolvedValueOnce({...valid, valid: false, missing_resources: [missing], replace_revision: "revision-1"})
            .mockResolvedValue({...valid, replace_revision: "revision-2"});
        const user = userEvent.setup();
        render(<FileUploadDialog open initialFile={sourceFile} target={{id: "lab#101", name: "Practice lab"}} />);

        await user.click(button("Validate"));
        await screen.findByText("Missing resources");
        await user.click(button("Preview removing missing references"));
        await screen.findByText(/The catalog specification changed/);
        expect(button("Save replacement").disabled).toBe(true);

        await user.click(button("Validate"));
        await screen.findByText(/The catalog specification changed/);
        expect(button("Save replacement").disabled).toBe(true);
        expect(upload).not.toHaveBeenCalled();
    });
});
