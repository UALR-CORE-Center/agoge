import {computeLabFileChecksum, type LabFileChecksumResult} from "./lab-files-crc32c";

const worker = self as unknown as {
    onmessage: (event: MessageEvent<Blob>) => void;
    postMessage: (result: LabFileChecksumResult) => void;
};

worker.onmessage = async ({data}) => {
    try {
        const checksum = await computeLabFileChecksum(data, loaded => worker.postMessage({type: "progress", loaded}));
        worker.postMessage({type: "complete", checksum});
    } catch {
        worker.postMessage({type: "read_error"});
    }
};
