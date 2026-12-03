import {SpecificationDocument} from "./specification.model";

export const specificationFile = (spec: SpecificationDocument, filename: string): File =>
    new File([JSON.stringify(spec, null, 2) + "\n"], filename, {type: "application/json"});

export const downloadSpecificationFile = (file: File) => {
    const url = URL.createObjectURL(file);
    const link = document.createElement("a");
    link.href = url;
    link.download = file.name;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
};
