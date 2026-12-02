import DownloadIcon from "@mui/icons-material/Download";
import SaveIcon from "@mui/icons-material/Save";
import {LoadingButton} from "@mui/lab";
import {
    Alert, Box, Button, CircularProgress, Container, Dialog, DialogActions, DialogContent,
    DialogTitle, Divider, Stack, Typography,
} from "@mui/material";
import {useModal} from "mui-modal-provider";
import {ReactNode, useEffect, useId, useRef, useState} from "react";
import {useNavigate, useParams} from "react-router-dom";
import {useForm} from "../../../../hooks/useForm";
import {useForms} from "../../../../hooks/useForms";
import {URL_TEACHER_CATALOG} from "../../../../router/urls";
import {CtfSpec} from "../../../../services/Ctf/ctf.model";
import {DocSummary} from "../../../../services/Documents/docs.model";
import {docsService} from "../../../../services/Documents/docs.service";
import {AgogeImage} from "../../../../services/Server/image.model";
import {imageService} from "../../../../services/Server/image.service";
import {NestedOsCatalogEntry} from "../../../../services/Server/nested.model";
import {nestedService} from "../../../../services/Server/nested.service";
import {serverService} from "../../../../services/Server/server.service";
import {LAB_TYPES} from "../../../../services/Specification/labType";
import {downloadSpecificationFile, specificationFile} from "../../../../services/Specification/specification-file";
import {SpecificationDocument} from "../../../../services/Specification/specification.model";
import {Assessment, AssessmentHttpCheck, ServerMachineTypes, SpecificationEdit, Summary} from "../../../../services/Specification/specificationEdit.model";
import {specificationEditService} from "../../../../services/Specification/specificationEdit.service";
import {ImageStates} from "../../../../types/AgogeStates";
import {UnitType} from "../../../../types/BuildConstants";
import SimpleSnackbar from "../../../Common/SnackBar/SnackBar";
import {blankCtfSpec, ctfSpecProblems} from "../../Ctf/CtfSpecEditor";
import {WireGuardStudentImageSelector} from "../../WireGuard/WireGuardStudentImageSelector";
import AssessmentForm from "./AssessmentForms/AssessmentForm";
import {AssessmentFormKeys} from "./AssessmentForms/AssessmentFormTypes";
import GeneratedAssessmentChecks, {isValidHttpCheck} from "./AssessmentForms/GeneratedAssessmentChecks";
import StartupScriptDialog from "./AssessmentForms/StartupScriptDialog";
import {useAssessmentForm} from "./AssessmentForms/useAssessmentForm";
import CtfForm from "./CtfForm";
import NetworkForm from "./NetworkForm";
import ServerForm from "./ServerForm/ServerForm";
import {ServerFormKeys} from "./ServerForm/ServerFormTypes";
import {isNestedImage, nestedCtfGuests} from "./ServerForm/nestedServer";
import {useServerForm} from "./ServerForm/useServerForm";
import SummaryForm from "./SummaryForm";
import WebApplicationForm from "./WebApplicationForm";
import {EditorFormFactory} from "./utils/EditorFormFactory";
import {CTF_UNIT_TYPE, EditorForms, EditorUnitType, NetworkFormKeys, SummaryFormKeys, WebApplicationFormKeys} from "./utils/EditorTypes";

interface Props {
    editId: string;
    onClose: () => void;
    onSaved: (result: {id: string}) => void | Promise<void>;
}

const errorMessage = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;
const instructionsId = (value: string | DocSummary) => (typeof value === "string" ? value : value?.uid) || null;

// Existing objects may contain fields without editor inputs. Capture the input
// values so publishing a summary edit does not rewrite untouched sections.
const formValues = (form: unknown): string => JSON.stringify(form, (key, value) =>
    ["error", "initialized", "validators", "extra"].includes(key) ? undefined : value);

interface CloudFormSnapshot {
    networks: string;
    servers: string;
    webApplications: string;
    assessment: string;
    assessmentChecks: string;
    ctf: string;
}

function EditorSection({title, children}: {title: string; children: ReactNode}) {
    const headingId = useId();
    return (
        <Box component="section" aria-labelledby={headingId} sx={{minWidth: 0}}>
            <Typography id={headingId} variant="h6" component="h2" gutterBottom>{title}</Typography>
            {children}
        </Box>
    );
}

export function SpecificationEditor(props: Props) {
    return <SpecificationDraft key={props.editId} {...props} />;
}

function SpecificationDraft({editId, onClose, onSaved}: Props) {
    const {showModal} = useModal();
    const cancelTitle = useId();
    const summaryForm = useForm({initialize: false});
    const networkForms = useForms({initialize: false});
    const webApplicationForms = useForms({initialize: false});
    const serverForm = useServerForm({initialize: false});
    const assessmentForm = useAssessmentForm({initialize: false});
    const [specification, setSpecification] = useState<{pending: boolean; data: SpecificationEdit | null}>({pending: true, data: null});
    const [teacherFiles, setTeacherFiles] = useState<DocSummary[]>([]);
    const [studentFiles, setStudentFiles] = useState<DocSummary[]>([]);
    const [images, setImages] = useState<{pending: boolean; data: AgogeImage[]}>({pending: true, data: []});
    const [machineTypes, setMachineTypes] = useState<{pending: boolean; data: ServerMachineTypes[]}>({pending: true, data: []});
    const [startupScripts, setStartupScripts] = useState<{pending: boolean; data: string[]}>({pending: true, data: []});
    const [nestedCatalog, setNestedCatalog] = useState<NestedOsCatalogEntry[]>([]);
    const [ctfDraft, setCtfDraft] = useState<CtfSpec | null>(null);
    const [assessmentChecks, setAssessmentChecks] = useState<AssessmentHttpCheck[]>([]);
    const [studentImage, setStudentImage] = useState("");
    const [imagesAvailable, setImagesAvailable] = useState(false);
    const [action, setAction] = useState<"save" | "download" | "cancel" | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [openCancel, setOpenCancel] = useState(false);
    const initialCloudForm = useRef<CloudFormSnapshot>();
    const draft = specification.data;
    const twinOnly = draft?.lab_type === "digital_twin";
    const managedCloud = draft?.managed_cloud_connection === true;
    const fullCloudForm = Boolean(draft && !twinOnly && !managedCloud);
    const unitType = summaryForm.form?.[SummaryFormKeys.summaryUnitType]?.value as EditorUnitType | undefined;
    const isCtf = fullCloudForm && unitType === CTF_UNIT_TYPE;
    const unitTypes = twinOnly || managedCloud ? [] : draft?.lab_type === "solo" ? [UnitType.SOLO, CTF_UNIT_TYPE] as EditorUnitType[]
        : draft?.lab_type ? [draft.unit_type] : undefined;
    const serverNames = serverForm.forms.map(form => form[ServerFormKeys.serverName].value as string).filter(Boolean);
    const assessmentCheckServers = serverForm.forms.flatMap(form => {
        const name = String(form[ServerFormKeys.serverName].value || "");
        const image = String(form[ServerFormKeys.serverBaseImage].value || "");
        const original = form[ServerFormKeys.serverName].extra;
        const imageRecord = images.data.find(item => item.image === image);
        const os = imageRecord?.os ?? (original?.image === image ? original?.details?.os : undefined);
        if (!name || !image || form[ServerFormKeys.serverSettingCommunity].value || form[ServerFormKeys.serverSettingWireGuardGateway].value
            || form[ServerFormKeys.serverSettingHide].value || original?.community_proxy || imageRecord?.nested
            || (os && String(os).toLowerCase() !== "linux")
            || (imageRecord && Number(imageRecord.status) !== ImageStates.CHECKED_IN)) return [];
        return [{name, image, os, saved: original?.name === name && original?.image === image}];
    });
    const networkOptions = (networkForms.forms ?? []).map(form => ({
        name: form[NetworkFormKeys.networkName].value,
        subnets: [{name: form[NetworkFormKeys.networkName].extra?.subnets?.[0]?.name ?? "default",
            ip_subnet: form[NetworkFormKeys.networkSubnets].value},
        ...(form[NetworkFormKeys.networkName].extra?.subnets?.slice(1) ?? [])],
        valid: !form[NetworkFormKeys.networkName].error && !form[NetworkFormKeys.networkSubnets].error,
    }));
    // Changes to cross-referenced values, rather than render-time container identity, trigger NIC validation.
    const networkSignature = JSON.stringify(networkOptions);
    const nicSignature = JSON.stringify(serverForm.forms.map(form => [form[ServerFormKeys.serverSettingCommunity].value,
        form[ServerFormKeys.serverNetworks].map(nic => [nic[ServerFormKeys.serverNicNetwork].value, nic[ServerFormKeys.serverNicIPv4Addr].value])]));

    useEffect(() => {
        let active = true;
        specificationEditService.get(editId).then(spec => {
            if (!active) return;
            summaryForm.handleInitialization(EditorFormFactory.generateSummaryForm(spec.summary, spec.ctf ? CTF_UNIT_TYPE
                : spec.unit_type || (spec.summary as Summary & {unit_type?: UnitType})?.unit_type || UnitType.SOLO));
            networkForms.handleInitialization((spec.networks ?? []).map(network => EditorFormFactory.generateNetworkForm(network)));
            webApplicationForms.handleInitialization((spec.web_applications ?? []).map(app => EditorFormFactory.generateWebAppForm(app)));
            serverForm.handleInitialization(spec.servers ?? []);
            const legacyAssessment = spec.assessment;
            const lmsOnly = spec.lms_quiz && !legacyAssessment?.questions?.length && !legacyAssessment?.assessment_script?.script;
            assessmentForm.handleInitialization(lmsOnly ? undefined : legacyAssessment ?? {questions: []}, spec.lms_quiz);
            setAssessmentChecks(legacyAssessment?.checks ?? []);
            setStudentImage(spec.student_image ?? "");
            setCtfDraft(spec.ctf ?? null);
            setSpecification({pending: false, data: spec});
        }).catch(err => {
            if (!active) return;
            setSpecification({pending: false, data: null});
            setError(errorMessage(err, "Could not load the specification draft."));
        });
        return () => { active = false; };
    }, [editId]);

    useEffect(() => {
        let active = true;
        docsService.get_list().then(({docs}) => {
            if (!active) return;
            setTeacherFiles(docs.filter(doc => doc.instruction_type === "teacher"));
            setStudentFiles(docs.filter(doc => doc.instruction_type === "student"));
        }).catch(() => undefined);
        return () => { active = false; };
    }, []);

    useEffect(() => {
        if (!fullCloudForm) return;
        let active = true;
        imageService.list().then(data => { if (active) setImages({pending: false, data}); })
            .catch(() => { if (active) setImages({pending: false, data: []}); });
        serverService.list_machine_types().then(data => { if (active) setMachineTypes({pending: false, data}); })
            .catch(() => { if (active) setMachineTypes({pending: false, data: []}); });
        specificationEditService.getStartupScripts().then(data => { if (active) setStartupScripts({pending: false, data}); })
            .catch(() => { if (active) setStartupScripts({pending: false, data: []}); });
        return () => { active = false; };
    }, [fullCloudForm]);

    useEffect(() => {
        if (!isCtf) return;
        let active = true;
        if (!ctfDraft) setCtfDraft(blankCtfSpec(summaryForm.form?.[SummaryFormKeys.summaryName]?.value || ""));
        nestedService.list_catalog().then(data => { if (active) setNestedCatalog(data); }).catch(() => undefined);
        return () => { active = false; };
    }, [isCtf]);

    useEffect(() => {
        const networks = Object.fromEntries(networkOptions.filter(network => network.valid).map(network => [network.name, network.subnets]));
        serverForm.validateNetworkAndServerNics(networks, unitType === UnitType.COMMUNITY);
    }, [networkSignature, nicSignature, unitType]);

    const cloudSnapshot = (): CloudFormSnapshot => ({
        networks: formValues(networkForms.forms),
        servers: formValues(serverForm.forms),
        webApplications: formValues(webApplicationForms.forms),
        assessment: formValues(assessmentForm.form),
        assessmentChecks: JSON.stringify(assessmentChecks),
        ctf: JSON.stringify(isCtf ? ctfDraft : null),
    });

    useEffect(() => {
        if (fullCloudForm && !initialCloudForm.current) initialCloudForm.current = cloudSnapshot();
    }, [fullCloudForm]);

    const changed = (current: CloudFormSnapshot, section: keyof CloudFormSnapshot) =>
        current[section] !== initialCloudForm.current?.[section];

    useEffect(() => {
        const syncFile = (key: SummaryFormKeys, options: DocSummary[]) => {
            const value = summaryForm.form?.[key]?.value;
            if (typeof value !== "string" || !value) return;
            const option = options.find(file => file.uid === value);
            if (option) summaryForm.handleInputChange(key, option);
        };
        syncFile(SummaryFormKeys.summaryTeacherInstructions, teacherFiles);
        syncFile(SummaryFormKeys.summaryStudentInstructions, studentFiles);
    }, [teacherFiles, studentFiles, summaryForm.form]);

    const uploadStartupScript = () => {
        showModal(StartupScriptDialog, {
            onClose: newFile => {
                if (!newFile) return;
                assessmentForm.updateAssessmentField(AssessmentFormKeys.assessmentScript, newFile);
                setStartupScripts(previous => ({...previous, data: [...new Set([...previous.data, newFile])]}));
                showModal(SimpleSnackbar, {message: "Assessment script added.", severity: "success"});
            },
        });
    };

    const authoredSpec = (): SpecificationDocument => {
        const summary = summaryForm.form!;
        const document: SpecificationDocument = {
            summary: {
                name: summary[SummaryFormKeys.summaryName].value,
                description: summary[SummaryFormKeys.summaryDescription].value,
                teacher_instructions_url: instructionsId(summary[SummaryFormKeys.summaryTeacherInstructions].value),
                student_instructions_url: instructionsId(summary[SummaryFormKeys.summaryStudentInstructions].value),
                author: summary[SummaryFormKeys.summaryAuthor].value,
                tags: summary[SummaryFormKeys.summaryTeachingConcepts].value,
            },
            unit_type: unitType === CTF_UNIT_TYPE ? UnitType.SOLO : unitType,
        };
        if (draft?.lab_type) document.lab_type = draft.lab_type;
        if (twinOnly) return document;
        if (managedCloud) return {...document, managed_cloud_connection: true, student_image: studentImage};

        const current = cloudSnapshot();
        if (changed(current, "networks")) document.networks = (networkForms.forms ?? []).map(form => {
            const name = form[NetworkFormKeys.networkName].value;
            const previous = form[NetworkFormKeys.networkName].extra;
            const subnet = previous?.subnets?.[0];
            return {
                ...previous,
                name,
                subnets: [{...subnet, name: subnet?.name ?? "default", ip_subnet: form[NetworkFormKeys.networkSubnets].value,
                    promiscuous_mode: form[NetworkFormKeys.networkPromiscuous].value}, ...(previous?.subnets?.slice(1) ?? [])],
            };
        });
        if (changed(current, "servers")) document.servers = serverForm.render(images.data);
        const assessmentChanged = changed(current, "assessment");
        let agogeAssessment = draft?.assessment;
        if (assessmentChanged) {
            const assessment = assessmentForm.render();
            const script = assessment.assessment_script;
            if (script?.script) {
                script.operating_system = serverForm.render(images.data).find(server => server.name === script.server)?.details?.os;
            } else {
                delete assessment.assessment_script;
            }
            const hasAssessment = !assessmentForm.isEmpty() || Boolean(script?.script);
            if (assessmentForm.isLMS) {
                document.lms_quiz = hasAssessment ? assessment : null;
            } else {
                agogeAssessment = hasAssessment ? {...draft?.assessment, ...(assessment as Assessment)} : undefined;
                if (agogeAssessment && !script?.script) delete agogeAssessment.assessment_script;
            }
        }
        if (changed(current, "assessmentChecks") || (assessmentChanged && !assessmentForm.isLMS)) {
            const hasLegacyAssessment = agogeAssessment?.questions?.length || agogeAssessment?.assessment_script?.script;
            document.assessment = hasLegacyAssessment || assessmentChecks.length ? {
                ...agogeAssessment,
                questions: agogeAssessment?.questions ?? [],
                checks: assessmentChecks,
            } : null;
        }
        if (changed(current, "ctf")) {
            document.ctf = isCtf && ctfDraft ? {...ctfDraft, name: ctfDraft.name.trim(), description: ctfDraft.description?.trim() || null,
                rules_url: ctfDraft.rules_url?.trim() || null} : null;
        }
        if (changed(current, "webApplications")) {
            document.web_applications = (webApplicationForms.forms ?? []).map(form => ({
                name: form[WebApplicationFormKeys.webAppName].value,
                host_name: form[WebApplicationFormKeys.webAppHostName].value,
                starting_directory: form[WebApplicationFormKeys.webAppStartingDirectory].value,
            }));
        }
        return document;
    };

    const firstInvalidSection = () => {
        if (summaryForm.hasErrors()) return EditorForms.Summary;
        if (managedCloud && (!imagesAvailable || !studentImage)) return "Student workstation image";
        if (!fullCloudForm) return null;
        const current = cloudSnapshot();
        if (changed(current, "networks") && networkForms.forms?.some((_, index) => networkForms.doesFormHaveErrors(index))) return EditorForms.Networks;
        if ((changed(current, "servers") || changed(current, "networks")) && serverForm.hasErrors()) return EditorForms.Servers;
        if (isCtf && (changed(current, "ctf") || changed(current, "servers"))
            && (!ctfDraft || ctfSpecProblems(ctfDraft, serverNames).length > 0)) return EditorForms.Ctf;
        if (changed(current, "webApplications")
            && webApplicationForms.forms?.some((_, index) => webApplicationForms.doesFormHaveErrors(index))) return EditorForms.WebApplications;
        if (changed(current, "assessment") && assessmentForm.hasErrors()) return EditorForms.Assessment;
        if (assessmentChecks.some(check => !isValidHttpCheck(check, serverNames))) return EditorForms.Assessment;
        return null;
    };

    const submit = async (submitAction: "save" | "download") => {
        if (!draft || action) return;
        const invalid = submitAction === "save" ? firstInvalidSection() : null;
        if (invalid) {
            setError(`Correct the fields in ${invalid} and try again.`);
            return;
        }
        setAction(submitAction);
        setError(null);
        try {
            const content = authoredSpec();
            if (submitAction === "save") {
                const result = await specificationEditService.publish(editId, content);
                await onSaved(result);
            } else {
                const {spec, filename} = await specificationEditService.download(editId, content);
                downloadSpecificationFile(specificationFile(spec, filename));
            }
        } catch (err) {
            setError(errorMessage(err, submitAction === "save" ? "Could not save the specification." : "Could not download the specification."));
        } finally {
            setAction(null);
        }
    };

    const discard = async () => {
        setError(null);
        setAction("cancel");
        try {
            await specificationEditService.del(editId);
            onClose();
        } catch (err) {
            setError(errorMessage(err, "Could not discard the specification draft."));
            setOpenCancel(false);
        } finally {
            setAction(null);
        }
    };

    const childProps = {specification, disableForm: action !== null};
    const labType = LAB_TYPES.find(type => type.id === draft?.lab_type);
    const ctfImageGuests = serverForm.forms.flatMap(form => {
        const name = form[ServerFormKeys.serverName].value;
        const image = images.data.find(item => item.image === form[ServerFormKeys.serverBaseImage].value);
        return name && isNestedImage(image) ? nestedCtfGuests(name, image.nested, nestedCatalog) : [];
    });

    return (
        <Stack spacing={2} sx={{minWidth: 0}}>
            <Stack direction="row" gap={1} flexWrap="wrap" justifyContent="flex-end" sx={{
                position: "sticky", top: 0, zIndex: 2, py: 1, bgcolor: "background.paper",
            }}>
                <Button onClick={() => setOpenCancel(true)} disabled={action !== null || specification.pending}>Cancel</Button>
                <LoadingButton startIcon={<DownloadIcon />} loading={action === "download"} loadingPosition="start"
                    disabled={!draft || action !== null} onClick={() => void submit("download")}>Download specification</LoadingButton>
                <LoadingButton variant="contained" startIcon={<SaveIcon />} loading={action === "save"} loadingPosition="start"
                    disabled={!draft || action !== null} onClick={() => void submit("save")}>Save specification</LoadingButton>
            </Stack>
            {error && <Alert severity="error" sx={{whiteSpace: "pre-wrap", overflowWrap: "anywhere"}}>{error}</Alert>}
            {specification.pending && <CircularProgress size={24} aria-label="Loading specification" />}
            {draft && summaryForm.form && (
                <Stack spacing={2.5} divider={<Divider flexItem />}>
                    <EditorSection title={EditorForms.Summary}>
                        {labType && (
                            <Box sx={{mb: 2}}>
                                <Typography fontWeight={600}>Lab type</Typography>
                                <Typography>{labType.label}</Typography>
                                <Typography variant="body2" color="text.secondary">{labType.description}</Typography>
                            </Box>
                        )}
                        <SummaryForm {...childProps} formHook={summaryForm} unitTypes={unitTypes}
                            teacherFiles={teacherFiles} studentFiles={studentFiles} />
                    </EditorSection>
                    {managedCloud && (
                        <EditorSection title="Cloud network connection">
                            <WireGuardStudentImageSelector open value={studentImage} onChange={setStudentImage}
                                onAvailabilityChange={setImagesAvailable} disabled={action !== null} />
                        </EditorSection>
                    )}
                    {fullCloudForm && <>
                        <EditorSection title={EditorForms.Networks}>
                            <NetworkForm {...childProps} formHooks={networkForms} serverForms={serverForm} />
                        </EditorSection>
                        <EditorSection title={EditorForms.Servers}>
                            <ServerForm {...childProps} serverForm={serverForm} images={images} machineTypes={machineTypes}
                                networks={networkOptions.filter(network => network.name && network.valid)} />
                        </EditorSection>
                        {isCtf && ctfDraft && <EditorSection title={EditorForms.Ctf}>
                            <CtfForm disableForm={childProps.disableForm} value={ctfDraft} onChange={setCtfDraft}
                                serverNames={serverNames} imageGuests={ctfImageGuests} />
                        </EditorSection>}
                        <EditorSection title={EditorForms.WebApplications}>
                            <WebApplicationForm {...childProps} formHooks={webApplicationForms} />
                        </EditorSection>
                        <EditorSection title={EditorForms.Assessment}>
                            <AssessmentForm {...childProps} assessmentFormHook={assessmentForm} startupScripts={startupScripts}
                                onUploadStartScript={uploadStartupScript} serverNames={serverNames} />
                            <GeneratedAssessmentChecks editId={editId} checks={assessmentChecks} servers={assessmentCheckServers}
                                onChange={setAssessmentChecks} disabled={childProps.disableForm} />
                        </EditorSection>
                    </>}
                </Stack>
            )}
            <Dialog open={openCancel} onClose={action ? undefined : () => setOpenCancel(false)} aria-labelledby={cancelTitle}>
                <DialogTitle id={cancelTitle}>Discard specification changes?</DialogTitle>
                <DialogContent>Changes made in this draft will be discarded.</DialogContent>
                <DialogActions>
                    <Button disabled={action !== null} onClick={() => setOpenCancel(false)}>Keep editing</Button>
                    <LoadingButton color="error" loading={action === "cancel"} onClick={() => void discard()}>Discard changes</LoadingButton>
                </DialogActions>
            </Dialog>
        </Stack>
    );
}

export default function Editor() {
    const {edit_id} = useParams<{edit_id: string}>();
    const navigate = useNavigate();
    const close = () => navigate(URL_TEACHER_CATALOG);
    return edit_id ? (
        <Container maxWidth="lg" sx={{py: 2}}>
            <Typography variant="h5" component="h1">Edit lab specification</Typography>
            <SpecificationEditor editId={edit_id} onClose={close} onSaved={close} />
        </Container>
    ) : null;
}
