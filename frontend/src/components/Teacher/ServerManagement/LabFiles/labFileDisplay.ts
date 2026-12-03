import {labFilesService, type LabFile, type LabFileVersion} from '../../../../services/LabFiles/lab-files.service';

export function formatLabFileSize(bytes: number): string {
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    const unit = bytes > 0 ? Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024))) : 0;
    const size = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1}).format(bytes / 1024 ** unit);
    return `${size} ${units[unit]}`;
}

export function formatLabFileDate(value: string, withTime = false): string {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat(undefined, {
        dateStyle: 'medium',
        ...(withTime ? {timeStyle: 'short'} : {}),
    }).format(date);
}

export async function downloadLabFile(item: LabFile, version: LabFileVersion) {
    const {url} = await labFilesService.download(item.id, version.id, item.source);
    const link = document.createElement('a');
    link.href = url;
    link.download = version.filename;
    link.rel = 'noopener noreferrer';
    document.body.append(link);
    try {
        link.click();
    } finally {
        link.remove();
    }
}
