export const LAB_TYPES = [
    {id: 'solo', label: 'Solo lab'},
    {id: 'community', label: 'Community lab'},
    {id: 'connected_cloud', label: 'Cloud-connected lab'},
    {id: 'digital_twin', label: 'Digital Twin Only'},
    {id: 'connected_cloud_digital_twin', label: 'Cloud-connected lab with digital twin'},
] as const;

export type LabType = (typeof LAB_TYPES)[number]['id'];
