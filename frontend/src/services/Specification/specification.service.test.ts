// @vitest-environment jsdom
import {beforeEach, describe, expect, it, vi} from "vitest";

import {downloadSpecificationFile} from "./specification-file";
import {specificationService} from "./specification.service";

const {get, post} = vi.hoisted(() => ({get: vi.fn(), post: vi.fn()}));

vi.mock("../api-request.service", () => ({apiService: {get, post, del: vi.fn()}}));
vi.mock("./specification-file", async importOriginal => ({
    ...await importOriginal<typeof import("./specification-file")>(),
    downloadSpecificationFile: vi.fn(),
}));

describe("lab specification JSON service", () => {
    beforeEach(() => vi.resetAllMocks());

    it("validates JSON by file rather than trusting browser MIME metadata", async () => {
        const file = new File(["{}"], "lab.JSON", {type: "application/octet-stream"});
        await specificationService.validateUpload(file, "lab#123", true);

        const [path, form, auth, headers] = post.mock.calls[0];
        expect(path).toBe("lab-specs/validate/");
        expect(auth).toBe(true);
        expect(headers).toEqual({"Content-Type": "multipart/form-data"});
        expect((form.get("file") as File).type).toBe("application/json");
        expect((form.get("file") as File).name).toBe("lab.json");
        expect(form.get("replace_spec_id")).toBe("lab#123");
        expect(form.get("remove_missing")).toBe("true");
    });

    it("saves only the reviewed file and replacement revision", async () => {
        const file = new File(["{}"], "lab.json", {type: "application/json"});
        await specificationService.upload(file, "lab#123", "checked-revision");

        const [path, form] = post.mock.calls[0];
        expect(path).toBe("lab-specs/upload/");
        expect(form.get("file")).toBe(file);
        expect(form.get("replace_spec_id")).toBe("lab#123");
        expect(form.get("replace_revision")).toBe("checked-revision");
        expect(form.has("remove_missing")).toBe(false);
    });

    it("encodes catalog IDs that contain a discriminator and downloads an editable JSON file", async () => {
        get.mockResolvedValue({filename: "lab.json", spec: {servers: []}, replace_revision: "current-revision"});
        await expect(specificationService.downloadSpecification("lab#123")).resolves.toBe("current-revision");

        expect(get).toHaveBeenCalledWith("lab-specs/lab%23123/download/");
        expect(downloadSpecificationFile).toHaveBeenCalledOnce();
        expect(vi.mocked(downloadSpecificationFile).mock.calls[0][0]).toMatchObject({
            name: "lab.json", type: "application/json",
        });
    });

    it("downloads the catalog template from its own endpoint", async () => {
        get.mockResolvedValue({filename: "template.json", spec: {}});
        await specificationService.downloadSpecificationTemplate();

        expect(get).toHaveBeenCalledWith("lab-specs/template/");
        expect(vi.mocked(downloadSpecificationFile).mock.calls[0][0].name).toBe("template.json");
    });
});
