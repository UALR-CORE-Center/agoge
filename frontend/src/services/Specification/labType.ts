export const LAB_TYPES = [
    {id: 'solo', label: 'Solo lab', description: 'Each student gets an isolated cloud workout.'},
    {id: 'community', label: 'Community lab', description: 'Students work in a shared cloud network.'},
    {id: 'connected_cloud', label: 'Cloud-connected lab',
        description: 'Choose a workstation image in the editor and a remote peer when you build.'},
    {id: 'digital_twin', label: 'Digital Twin Only',
        description: 'Build opens headset session setup with the lab name filled in.'},
    {id: 'connected_cloud_digital_twin', label: 'Cloud-connected lab with digital twin',
        description: 'Choose a remote peer when you build. Then open Manage digital twin on the built lab.'},
] as const;

export type LabType = (typeof LAB_TYPES)[number]['id'];
