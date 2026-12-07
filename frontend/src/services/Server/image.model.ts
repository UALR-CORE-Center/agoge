import {HumanInteraction} from "../Specification/specification.model";
import {NestedBuildStatus, NestedHostSpec} from "./nested.model";

interface InitializeParams {
    diskSizeGb: number;
    sourceImage: string;
    type: string;
}

export interface ImageDisk {
    autoDelete: boolean;
    boot: boolean;
    initializeParams: InitializeParams;
}

export interface ImageOperation {
    action: 'check_out' | 'check_in' | 'discard' | 'delete';
    phase: 'provisioning' | 'stopping' | 'snapshotting' | 'replacing_image' | 'imaging' | 'waiting_for_image' | 'verifying' | 'cleaning_up' | 'deleting' | 'failed';
    updated_at: string;
    message?: string | null;
}

export interface AgogeImage {
    id: string;
    add_disk: string;
    description: string;
    disks: ImageDisk[];
    dns_record: string;
    human_interaction: HumanInteraction[];
    image: string;
    in_use_by: string;
    machine_type: string;
    name: string;
    os: string;
    self_link: string;
    labels: string[];
    state: number;
    state_timestamp: string;
    status: number;
    tags: string[];
    base_family?: string;
    image_exists?: boolean;
    architecture?: string | null;
    is_shared?: boolean;
    can_edit_shared?: boolean;
    can_recheck_image?: boolean;
    source_project?: string | null;
    image_operation?: ImageOperation | null;
    // Present only on nested lab host images.
    nested?: NestedHostSpec | null;
    nested_build?: NestedBuildStatus | null;
}

export interface ImageSummary {
    architecture?: string | null;
    name: string;
    disk_size: string;
    self_link: string;
    os: string;
    description?: string;
    base_family?: string;
}


export interface GlobalComputeImage {
    architecture?: string | null;
    uuid: string;
    name: string;
    image: string;
    project: string;
    family: string;
    is_enabled: boolean;
    creationTimestamp: string;
    self_link: string;
    disk_size?: string;
    os?: string;
    description?: string;
}


export interface ImageSummaryLists {
    custom: ImageSummary[];
    project: GlobalComputeImage[];
}
