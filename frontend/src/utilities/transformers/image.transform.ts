import type {AgogeImage} from "../../services/Server/image.model"
import {transformToNestedBuildStatus, transformToNestedHostSpec} from "./nested.transform";

export const transformToAgogeImage = (data: any): AgogeImage => {
    return {
        id: data.id ?? '',
        add_disk: data.add_disk,
        description: data.description,
        disks: data.disks,
        dns_record: data.dns_record,
        human_interaction: data.human_interaction,
        image: data.image,
        image_exists: data.image_exists,
        architecture: data.architecture,
        base_family: data.base_family,
        is_shared: data.is_shared === true,
        can_edit_shared: data.can_edit_shared === true,
        can_recheck_image: data.can_recheck_image === true,
        source_project: data.source_project ?? null,
        image_operation: data.image_operation ?? null,
        in_use_by: data.in_use_by,
        machine_type: data.machine_type,
        name: data.name,
        os: data.os,
        self_link: data.self_link,
        labels: data.labels,
        state: data.state,
        state_timestamp: data.state_timestamp,
        status: data.status,
        tags: data.tags,
        nested: data.nested ? transformToNestedHostSpec(data.nested) : null,
        nested_build: data.nested_build ? transformToNestedBuildStatus(data.nested_build) : null,
    };
};

export const transformToAgogeImageList = (data: any[]): AgogeImage[] =>{
    return data.map(transformToAgogeImage)
}
