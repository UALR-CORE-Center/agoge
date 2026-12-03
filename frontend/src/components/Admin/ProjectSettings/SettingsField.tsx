import {
    Box,
    Chip,
    FormControlLabel,
    Switch,
    TextField,
    Typography,
} from "@mui/material";
import {useId} from "react";
import type {
    ProjectSettingsSecret,
    ProjectSettingsSecretStatus,
    ProjectSettingsUpdate,
} from "../../../services/Admin/projectSettings.model";

type FieldOptions = {
    label: string;
    description: string;
    placeholder?: string;
};

export type ProjectSettingField = FieldOptions & (
    {key: ProjectSettingsSecret; type: "password"; configured: ProjectSettingsSecretStatus}
    | ({
        key: Exclude<keyof ProjectSettingsUpdate, ProjectSettingsSecret>;
        required?: boolean;
    } & (
        {type: "text" | "email" | "url" | "boolean"}
        | {type: "number"; min: number; max: number}
    ))
);

export type ProjectSettingValue = string | number | boolean | null;

interface Props {
    field: ProjectSettingField;
    currentValue: ProjectSettingValue;
    editValue?: string | boolean;
    disabled: boolean;
    onChange: (value: string | boolean) => void;
}

export const SettingsField = ({field, currentValue, editValue, disabled, onChange}: Props) => {
    const inputId = useId();
    const descriptionId = `${inputId}-description`;
    const secret = field.type === "password";
    const helperText = secret && currentValue ? "Leave blank to keep the current value." : undefined;

    const displayValue = () => {
        if (secret) {
            return <Chip label={currentValue ? "Configured" : "Not configured"} size="small" variant="outlined" />;
        }
        if (field.type === "boolean") {
            return <Typography variant="body2">{currentValue ? "Enabled" : "Disabled"}</Typography>;
        }
        return (
            <Typography variant="body2" sx={{overflowWrap: "anywhere"}}>
                {currentValue ?? "Not configured"}
            </Typography>
        );
    };

    const input = () => {
        if (field.type === "boolean") {
            return (
                <FormControlLabel
                    control={<Switch
                        checked={editValue === true}
                        disabled={disabled}
                        onChange={(_, checked) => onChange(checked)}
                        slotProps={{input: {"aria-label": field.label, "aria-describedby": descriptionId}}}
                    />}
                    label={editValue ? "Enabled" : "Disabled"}
                />
            );
        }

        return (
            <TextField
                autoComplete={secret ? "new-password" : "off"}
                disabled={disabled}
                fullWidth
                helperText={helperText}
                id={inputId}
                onChange={event => onChange(event.target.value)}
                placeholder={secret && currentValue ? "Enter a replacement" : field.placeholder}
                required={!secret && field.required}
                size="small"
                slotProps={{htmlInput: {
                    "aria-label": field.label,
                    "aria-describedby": helperText ? `${descriptionId} ${inputId}-helper-text` : descriptionId,
                    ...(field.type === "number" ? {min: field.min, max: field.max, step: 1} : {}),
                }}}
                type={field.type}
                value={editValue ?? ""}
            />
        );
    };

    return (
        <Box sx={{
            display: "grid",
            gridTemplateColumns: {xs: "1fr", sm: "minmax(0, 1fr) minmax(0, 1fr)"},
            alignItems: "center",
            gap: {xs: 0.75, sm: 3},
            py: 1.75,
        }}>
            <Box>
                <Typography variant="subtitle2">{field.label}</Typography>
                <Typography variant="body2" color="text.secondary" id={descriptionId}>
                    {field.description}
                </Typography>
            </Box>
            <Box sx={{minWidth: 0}}>{editValue === undefined ? displayValue() : input()}</Box>
        </Box>
    );
};
