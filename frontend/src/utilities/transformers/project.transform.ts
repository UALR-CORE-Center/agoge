import {ProjectSettingsModel} from "../../services/Admin/projectSettings.model";

export const transformToProjectSettings = (data: any): ProjectSettingsModel => {
    return {
        classroom_user: data?.classroom_user,
        max_workspaces: data?.max_workspaces,
        spec_bucket: data?.spec_bucket,
        student_workout_firewall: data?.student_workout_firewall,
        wireguard_dns_prefix: data?.wireguard_dns_prefix,
        wireguard_dns_suffix: data?.wireguard_dns_suffix,
        wireguard_port: data?.wireguard_port,
        mqtt_url: data?.mqtt_url,
        mqtt_wss_url: data?.mqtt_wss_url,
        mqtt_admin_username: data?.mqtt_admin_username,
        mqtt_admin_password_configured: data?.mqtt_admin_password_configured === true,
        mqtt_credential_key_configured: data?.mqtt_credential_key_configured === true,
        assessment_llm_enabled: data?.assessment_llm_enabled === true,
        assessment_llm_model: data?.assessment_llm_model,
        assessment_llm_api_key_configured: data?.assessment_llm_api_key_configured === true,
    }
}
