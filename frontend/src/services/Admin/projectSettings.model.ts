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
}

export type ProjectSettingsSecretStatus = 'mqtt_admin_password_configured' | 'mqtt_credential_key_configured';
export type ProjectSettingsSecret = 'mqtt_admin_password' | 'mqtt_credential_key';

export type ProjectSettingsUpdate = Omit<ProjectSettingsModel, ProjectSettingsSecretStatus> &
    Partial<Record<ProjectSettingsSecret, string>>;
