const readSize = 4 * 1024 * 1024;
const crcTable = Uint32Array.from({length: 256}, (_, byte) => {
    let crc = byte;
    for (let bit = 0; bit < 8; bit += 1) {
        crc = (crc >>> 1) ^ ((crc & 1) ? 0x82f63b78 : 0);
    }
    return crc;
});

export type LabFileChecksumResult =
    | {type: "progress"; loaded: number}
    | {type: "complete"; checksum: string}
    | {type: "read_error"};

export async function computeLabFileChecksum(
    blob: Blob, report: (loaded: number) => void, signal?: AbortSignal,
): Promise<string> {
    signal?.throwIfAborted();
    let crc = 0xffffffff;
    let lastReport = performance.now();
    for (let offset = 0; offset < blob.size; offset += readSize) {
        const end = Math.min(offset + readSize, blob.size);
        const bytes = new Uint8Array(await blob.slice(offset, end).arrayBuffer());
        signal?.throwIfAborted();
        for (let index = 0; index < bytes.length; index += 1) {
            crc = crcTable[(crc ^ bytes[index]) & 0xff] ^ (crc >>> 8);
        }
        const now = performance.now();
        if (end === blob.size || now - lastReport >= 100) {
            lastReport = now;
            report(end);
        }
    }

    const checksum = new Uint8Array(4);
    new DataView(checksum.buffer).setUint32(0, (crc ^ 0xffffffff) >>> 0);
    return btoa(String.fromCharCode(...checksum));
}
