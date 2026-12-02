export interface ProjectSettingsModel {
    classroom_user?: string | null;
    max_workspaces?: number | null;
    spec_bucket?: string | null;
    student_workout_firewall?: boolean;
    wireguard_dns_prefix?: string | null;
    wireguard_dns_suffix?: string | null;
    wireguard_port?: number | null;
    mqtt_url?: string | null;
    mqtt_wss_url?: string | null;
    mqtt_admin_username?: string | null;
    mqtt_admin_password_configured?: boolean;
    mqtt_credential_key_configured?: boolean;
    assessment_llm_enabled?: boolean;
    assessment_llm_model?: string;
    assessment_llm_api_key_configured?: boolean;
}

export type ProjectSettingsSecret = 'mqtt_admin_password' | 'mqtt_credential_key' | 'assessment_llm_api_key';
export type ProjectSettingsSecretStatus = `${ProjectSettingsSecret}_configured`;

export type ProjectSettingsUpdate = Omit<ProjectSettingsModel, ProjectSettingsSecretStatus> &
    Partial<Record<ProjectSettingsSecret, string>>;
