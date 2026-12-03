import type {Server} from "../Specification/specification.model";
import {Dictionary, ListOfDictionaries} from "../../types/Common";

export interface WorkoutTopologyConnection {
    protocol: 'ssh' | 'rdp' | 'vnc';
    index: number;
    label?: string | null;
}

export interface WorkoutTopologyNode {
    id: string;
    label: string;
    kind: 'server' | 'gateway' | 'subnet';
    group: 'cloud' | 'physical';
    scope: 'workout' | 'shared';
    addresses: string[];
    cidr?: string | null;
    server_name?: string | null;
    state?: string | null;
    connections?: WorkoutTopologyConnection[];
}

export interface WorkoutTopologyEdge {
    source: string;
    target: string;
    kind: 'network' | 'wireguard';
}

export interface WorkoutTopology {
    nodes: WorkoutTopologyNode[];
    edges: WorkoutTopologyEdge[];
}

export type WorkoutServer = Pick<Server, 'name' | 'hidden' | 'nics' | 'human_interaction' | 'community_server'> & {
    hostname?: string | null;
    dns_hostname?: string | null;
    community_proxy?: boolean;
};

export interface Workout {
    id: string;
    action: number;
    assessment?: Dictionary;
    build_type: string;
    expires: number;
    firewall_rules?: ListOfDictionaries;
    lms_integration?: Dictionary;
    networks?: ListOfDictionaries;
    parent_build_type: string;
    parent_id: string;
    prev_state: number;
    proxy_connections?: ListOfDictionaries;
    servers?: WorkoutServer[];
    state: string;
    student_email: string;
    student_name?: string;
    shutoff_timestamp?: number;
    unit_type: string;
    summary?: Dictionary;
    web_applications?: ListOfDictionaries;
    student_external_ip_addresses?: string[];
}

export interface WorkoutState extends Partial<Workout> {
    id: string,
    state: string,
}

export interface WorkoutId extends Partial<Workout> {
    build_id: string;
    exists: boolean
}

export interface WorkoutFull extends Partial<Workout>{
    workout: Workout;
    servers?: WorkoutServer[];
    topology?: WorkoutTopology | null;
}

export interface WorkoutAssessment extends Partial<Workout>{
    questions: Dictionary;
}
