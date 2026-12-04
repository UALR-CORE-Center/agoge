import {
    Alert,
    Box,
    Button,
    Container,
    Divider,
    Paper,
    Skeleton,
    Stack,
    Typography,
} from "@mui/material";
import {Fragment, useCallback, useEffect, useState} from "react";
import type {FormEvent} from "react";
import {adminService} from "../../../services/Admin/admin.service";
import type {ProjectSettingsModel, ProjectSettingsUpdate} from "../../../services/Admin/projectSettings.model";
import {AiUsagePanel} from "./AiUsagePanel";
import {LabFilesConfigurationPanel} from "./LabFilesConfigurationPanel";
import {SettingsField} from "./SettingsField";
import type {ProjectSettingField, ProjectSettingValue} from "./SettingsField";

interface Section {
    id: string;
    title: string;
    fields: ProjectSettingField[];
}

const sections: Section[] = [
    {
        id: "lab-provisioning",
        title: "Lab provisioning",
        fields: [
            {
                key: "max_workspaces",
                label: "Maximum workspaces",
                description: "The workspace limit for this project.",
                type: "number",
                min: 10,
                max: 1000,
                required: true,
            },
            {
                key: "spec_bucket",
                label: "Build specification bucket",
                description: "The Google Cloud Storage bucket for lab build specifications.",
                type: "text",
            },
            {
                key: "student_workout_firewall",
                label: "Student IP restrictions",
                description: "Restrict student lab access by IP address.",
                type: "boolean",
            },
        ],
    },
    {
        id: "google-classroom",
        title: "Google Classroom",
        fields: [
            {
                key: "classroom_user",
                label: "Classroom account",
                description: "The email address used for Google Classroom build automation.",
                type: "email",
            },
        ],
    },
    {
        id: "ai-integration",
        title: "AI Integration",
        fields: [
            {
                key: "ai_enabled",
                label: "Enable AI integration",
                description: "Allow Agoge features such as assessment check generation to use the project's AI settings.",
                type: "boolean",
            },
            {
                key: "ai_model",
                label: "OpenAI model ID",
                description: "The default OpenAI model for this project.",
                placeholder: "gpt-4o-mini",
                type: "text",
                required: true,
            },
            {
                key: "ai_api_key",
                label: "OpenAI API key",
                description: "The project credential Agoge uses for OpenAI requests.",
                configured: "ai_api_key_configured",
                type: "password",
            },
        ],
    },
    {
        id: "cloud-connection",
        title: "Cloud Connection",
        fields: [
            {
                key: "wireguard_dns_prefix",
                label: "WireGuard DNS prefix",
                description: "The first part of the public gateway hostname. Defaults to wg.",
                type: "text",
            },
            {
                key: "wireguard_dns_suffix",
                label: "WireGuard DNS suffix",
                description: "The domain for public gateway hostnames. Defaults to this site's shared DNS suffix.",
                type: "text",
            },
            {
                key: "wireguard_port",
                label: "WireGuard UDP port",
                description: "The public gateway listener port. Defaults to 51820.",
                type: "number",
                min: 1,
                max: 65535,
            },
        ],
    },
    {
        id: "digital-twin",
        title: "Digital Twin",
        fields: [
            {
                key: "mqtt_url",
                label: "MQTT broker URL",
                description: "The secure broker address for lab publishers and MQTT clients. Use this site's shared DNS domain or an approved broker hostname.",
                placeholder: "mqtts://mqtt.agoge-labs.com:8883",
                type: "url",
            },
            {
                key: "mqtt_wss_url",
                label: "Headset WebSocket URL",
                description: "An optional secure WebSocket endpoint for compatible headsets.",
                type: "url",
            },
            {
                key: "mqtt_admin_username",
                label: "Broker management username",
                description: "The account Agoge uses to manage session access on the broker.",
                type: "text",
            },
            {
                key: "mqtt_admin_password",
                label: "Broker management password",
                description: "Enter the password when configuring the broker or changing its URL or management username.",
                configured: "mqtt_admin_password_configured",
                type: "password",
            },
            {
                key: "mqtt_credential_key",
                label: "Session credential key",
                description: "The server key Agoge uses to generate session passwords. Use at least 32 bytes and end active sessions before replacing it.",
                configured: "mqtt_credential_key_configured",
                type: "password",
            },
        ],
    },
];

type EditValues = Partial<Record<keyof ProjectSettingsUpdate, string | boolean>>;
type Edit = {section: Section; values: EditValues};

const readSetting = (settings: ProjectSettingsModel, field: ProjectSettingField): ProjectSettingValue =>
    (field.type === "password" ? settings[field.configured] : settings[field.key]) ?? null;

const getEditValue = (settings: ProjectSettingsModel, field: ProjectSettingField) => {
    const value = readSetting(settings, field);
    if (field.type === "password") return "";
    if (field.type === "boolean") return value === true;
    return value === null ? "" : String(value);
};

const getChanges = (settings: ProjectSettingsModel, edit: Edit): ProjectSettingsUpdate => {
    const changes = edit.section.fields.flatMap<[keyof ProjectSettingsUpdate, ProjectSettingValue]>(field => {
        const value = edit.values[field.key];
        if (value === undefined || value === getEditValue(settings, field)) return [];

        if (typeof value === "boolean" || field.type === "password") return [[field.key, value]];
        const trimmedValue = value.trim();
        const newValue = trimmedValue ? (field.type === "number" ? Number(trimmedValue) : trimmedValue) : null;
        return [[field.key, newValue]];
    });
    return Object.fromEntries(changes);
};

export const ProjectSettings = () => {
    const [settings, setSettings] = useState<ProjectSettingsModel | null>(null);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState("");
    const [edit, setEdit] = useState<Edit | null>(null);
    const [saving, setSaving] = useState(false);
    const [saveError, setSaveError] = useState("");
    const [savedSection, setSavedSection] = useState<Section | null>(null);

    const loadSettings = useCallback(async () => {
        setLoading(true);
        setLoadError("");
        try {
            setSettings(await adminService.get_project_settings());
        } catch {
            setLoadError("Project settings could not be loaded.");
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        void loadSettings();
    }, [loadSettings]);

    const startEdit = (section: Section) => {
        setSavedSection(null);
        setSaveError("");
        setEdit({section, values: {}});
    };

    const saveSettings = async () => {
        if (!settings || !edit || saving) return;
        const changes = getChanges(settings, edit);

        if (Object.keys(changes).length === 0) {
            setEdit(null);
            return;
        }

        setSaving(true);
        setSaveError("");
        try {
            await adminService.update_project_settings(changes);
        } catch (error) {
            setSaveError(error instanceof Error ? error.message : "Settings could not be saved.");
            setSaving(false);
            return;
        }

        setEdit(null);
        setSavedSection(edit.section);
        setSettings(null);
        await loadSettings();
        setSaving(false);
    };

    return (
        <Container maxWidth="md" sx={{py: {xs: 2, sm: 4}}}>
            <Stack spacing={2}>
                <Typography variant="h4" component="h1">Project settings</Typography>
                {loading && <Skeleton variant="rounded" height={190} />}
                {loadError && (
                    <Alert severity="error" action={<Button color="inherit" onClick={loadSettings}>Retry</Button>}>
                        {savedSection ? "Changes were saved. " : ""}{loadError}
                    </Alert>
                )}
                <LabFilesConfigurationPanel />
                {settings && sections.map(section => {
                    const activeEdit = edit?.section === section ? edit : null;

                    return (
                        <Paper
                            variant="outlined"
                            component="form"
                            key={section.id}
                            aria-labelledby={`${section.id}-heading`}
                            onSubmit={(event: FormEvent<HTMLFormElement>) => {
                                event.preventDefault();
                                if (activeEdit) void saveSettings();
                            }}
                            sx={{px: {xs: 2, sm: 3}, py: 2}}
                        >
                            <Stack direction="row" alignItems="center" justifyContent="space-between" gap={2} mb={0.5}>
                                <Typography variant="h6" component="h2" id={`${section.id}-heading`}>
                                    {section.title}
                                </Typography>
                                {!activeEdit && (
                                    <Button
                                        disabled={Boolean(edit) || saving}
                                        onClick={() => startEdit(section)}
                                        aria-label={`Edit ${section.title} settings`}
                                    >
                                        Edit
                                    </Button>
                                )}
                            </Stack>
                            <Divider />
                            {section.fields.map((field, index) => (
                                <Fragment key={field.key}>
                                    {index > 0 && <Divider />}
                                    <SettingsField
                                        field={field}
                                        currentValue={readSetting(settings, field)}
                                        editValue={activeEdit
                                            ? activeEdit.values[field.key] ?? getEditValue(settings, field)
                                            : undefined}
                                        disabled={saving}
                                        onChange={value => setEdit(previous => previous && {
                                            ...previous,
                                            values: {...previous.values, [field.key]: value},
                                        })}
                                    />
                                </Fragment>
                            ))}
                            {savedSection === section && <Alert severity="success">Settings saved.</Alert>}
                            {activeEdit && (
                                <Stack gap={1.5} mt={1}>
                                    {saveError && <Alert severity="error">{saveError}</Alert>}
                                    <Stack direction="row" justifyContent="flex-end" gap={1}>
                                        <Button type="button" onClick={() => setEdit(null)} disabled={saving}>
                                            Cancel
                                        </Button>
                                        <Button type="submit" variant="contained" disabled={saving}>
                                            {saving ? "Saving…" : "Save settings"}
                                        </Button>
                                    </Stack>
                                </Stack>
                            )}
                            {section.id === "ai-integration" && <AiUsagePanel />}
                        </Paper>
                    );
                })}
            </Stack>
        </Container>
    );
};
