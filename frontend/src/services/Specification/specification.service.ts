import {
    URL_SPEC_API_BASE,
    URL_SPEC_API_DOWNLOAD,
    URL_SPEC_API_TEMPLATE,
    URL_SPEC_API_UPLOAD,
    URL_SPEC_API_VALIDATE,
    URL_SPEC_API_ITEM,
} from "../../router/urls";
import formatString from "../../utilities/formatString";
import {
    transformToSpecificationList,
    transformToSpecification,
} from "../../utilities/transformers/specification.transform";
import { apiService } from "../api-request.service";
import {downloadSpecificationFile, specificationFile} from "./specification-file";
import {Specification, SpecificationDownload, SpecificationValidationReport} from "./specification.model";

const get = async (specId: string) => {
    const endpoint = formatString(URL_SPEC_API_ITEM, {"ITEM_ID": specId}, true);
    return await apiService.get<Specification>(endpoint, null, true, transformToSpecification);
};

const list = async () => {
    return await apiService.get<Specification[]>(
        URL_SPEC_API_BASE,
        null,
        true,
        transformToSpecificationList
    );
};

const fileForm = (file: File, replaceSpecId?: string) => {
    const form = new FormData();
    const filename = file.name.replace(/\.json$/i, ".json");
    const jsonFile = file.type === "application/json" && file.name === filename
        ? file : new File([file], filename, {type: "application/json"});
    form.append("file", jsonFile);
    if (replaceSpecId) {
        form.append("replace_spec_id", replaceSpecId);
    }
    return form;
};

const multipartHeaders = {"Content-Type": "multipart/form-data"};

const validateUpload = (file: File, replaceSpecId?: string, removeMissing = false) => {
    const form = fileForm(file, replaceSpecId);
    if (removeMissing) {
        form.append("remove_missing", "true");
    }
    return apiService.post<SpecificationValidationReport>(URL_SPEC_API_VALIDATE, form, true, multipartHeaders);
};

const upload = (file: File, replaceSpecId?: string, replaceRevision?: string | null) => {
    const form = fileForm(file, replaceSpecId);
    if (replaceSpecId && replaceRevision) {
        form.append("replace_revision", replaceRevision);
    }
    return apiService.post<{id: string}>(URL_SPEC_API_UPLOAD, form, true, multipartHeaders);
};

const getSpecificationDownload = (specId: string) => {
    const endpoint = formatString(URL_SPEC_API_DOWNLOAD, {ITEM_ID: specId}, true);
    return apiService.get<SpecificationDownload>(endpoint);
};

const getSpecificationFile = async (specId: string) => {
    const {spec, filename} = await getSpecificationDownload(specId);
    return specificationFile(spec, filename);
};

const downloadSpecification = async (specId: string) => {
    const {spec, filename, replace_revision} = await getSpecificationDownload(specId);
    downloadSpecificationFile(specificationFile(spec, filename));
    return replace_revision;
};

const downloadSpecificationTemplate = async () => {
    const {spec, filename} = await apiService.get<SpecificationDownload>(URL_SPEC_API_TEMPLATE);
    downloadSpecificationFile(specificationFile(spec, filename));
};

const del = async (specId: string) => {
    const endpoint = formatString(URL_SPEC_API_ITEM, {"ITEM_ID": specId}, true);
    return await apiService.del(endpoint, true);
}

export const specificationService = {
    get,
    list,
    validateUpload,
    upload,
    getSpecificationFile,
    downloadSpecification,
    downloadSpecificationTemplate,
    del
};
