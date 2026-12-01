import {useEffect, useState} from "react";
import {AgogeImage} from "../../../../../services/Server/image.model";
import {SubNetwork} from "../../../../../services/Specification/specification.model";
import {Server} from "../../../../../services/Specification/specificationEdit.model";
import {
    IServerForm,
    IServerFormField,
    IServerFormNetworks,
    IServerValidationFn,
    ServerFormKeys
} from "./ServerFormTypes";

type Nic = NonNullable<Server["nics"]>[number];

export interface IUseServerForm {
    forms: IServerForm[]
    handleInitialization: (servers: Server[]) => void;

    addServer: () => void;
    removeServer: (idx: number) => void;

    handleServerValueChange: (k: keyof IServerForm, value: any, idx: number) => void;
    handleNicValueChange: (k: keyof IServerFormNetworks, value: any, serverIdx: number, nicIdx: number) => void;

    addNic: (serverIdx: number) => void;
    removeNic: (serverIdx: number, nicIdx: number) => void;


    hasErrors: () => boolean;
    doesServerHaveErrors: (serverIdx: number) => boolean;
    doesServerNetworkHaveErrors: (serverIdx: number) => boolean;
    doesNicHaveErrors: (nic: IServerFormNetworks) => boolean;

    validateNetworkAndServerNics: (
        networkLookup: Record<string, SubNetwork[]>,
        isCommunityBuild?: boolean
    ) => void;

    getField: (key: (keyof IServerForm | keyof IServerFormNetworks), serverIdx: number, nicIndex?: number) => IServerFormField
    isEmpty: () => boolean;

    render: (images: AgogeImage[]) => Server[];
}

export const useServerForm = ({rawData, initialize}: { rawData?: Server[], initialize: boolean }): IUseServerForm => {
    const [forms, setForms] = useState<IServerForm[]>([])

    useEffect(() => {
        if (initialize && !!rawData) {
            alert("Form initialized with null value")
        }

        if (initialize && rawData) {
            handleInitialization(rawData);
        }

    }, [initialize, rawData]);


    const handleInitialization = (servers: Server[] | null = null): void => {
        const initializedForms: IServerForm[] = [];
        for (const server of servers || []) {
            initializedForms.push(
                createServer(server)
            );
        }

        setForms(initializedForms);
    }


    const createServer = (server: Server | null = null): IServerForm => {
        const serverForm: IServerForm = {
            [ServerFormKeys.serverName]: {
                ...createDefaultFormFieldMeta(server?.name || '', [requiredValidator, serverNameValidator]),
                extra: server,
            },
            [ServerFormKeys.serverBaseImage]: {
                ...createDefaultFormFieldMeta(server?.image || '', [requiredValidator])
            },
            [ServerFormKeys.serverSettingHide]: {
                ...createDefaultFormFieldMeta(server?.hidden || false, [])
            },
            [ServerFormKeys.serverSettingsMachineType]: {
                ...createDefaultFormFieldMeta(server?.machine_type || '', [])
            },
            [ServerFormKeys.serverSettingsDiskSizeGb]: { // TODO: Add server disk size validator to enforce min size constraint
                ...createDefaultFormFieldMeta(server?.disk_size || 0, [])
            },
            [ServerFormKeys.serverSettingCommunity]: {
                ...createDefaultFormFieldMeta(server?.community_server || false, [])
            },
            [ServerFormKeys.serverSettingWireGuardGateway]: {
                ...createDefaultFormFieldMeta(server?.wireguard_gateway || false, [])
            },
            [ServerFormKeys.serverSettingCanIpForward]: {
                ...createDefaultFormFieldMeta(server?.can_ip_forward || false, [])
            },
            [ServerFormKeys.serverSettingDeny]: {
                ...createDefaultFormFieldMeta(server?.tags?.includes("deny-outbound") || false, [])
            },
            [ServerFormKeys.serverSettingTags]: {
                ...createDefaultFormFieldMeta(
                    server?.tags?.filter(tag => tag !== "deny-outbound").join(", ") || '',
                    []
                )
            },
            [ServerFormKeys.serverStartupScript]: {
                ...createDefaultFormFieldMeta(server?.startup_script || '', [])
            },
            // Routes are configured in JSON today, but retaining them here prevents
            // an unrelated visual edit from removing them from an existing server.
            [ServerFormKeys.serverRoutes]: {
                ...createDefaultFormFieldMeta(server?.routes || [], [])
            },
            // Saved connections are kept only when they include nested guest ones; otherwise render() keeps
            // following the image's connections, as it always has
            [ServerFormKeys.serverHumanInteraction]: {
                ...createDefaultFormFieldMeta(
                    server?.human_interaction?.some(connection => connection.nested_guest || connection.alias_index != null || connection.port != null)
                        ? server.human_interaction
                        : null,
                    []
                )
            },
            [ServerFormKeys.serverNetworks]: []
        }

        for (const [key, value] of Object.entries(serverForm)) {
            if (!Array.isArray(value)) {
                validateFormField(key, value, serverForm, forms.length - 1, -1);
            }
        }


        let nicIdx = 0;
        for (const nic of (server?.nics || [])) {
            const formNic = createNetworkNicForm(nic);
            serverForm[ServerFormKeys.serverNetworks].push(formNic)

            validateNic(formNic, forms.length - 1, nicIdx, serverForm);
            nicIdx += 1;
        }

        return serverForm
    }

    const createNetworkNicForm = (nic: Nic | null = null): IServerFormNetworks => {
        return {
            [ServerFormKeys.serverNicNetwork]: {
                ...createDefaultFormFieldMeta(nic?.network || '', [requiredValidator]),
                extra: nic,
            },
            [ServerFormKeys.serverNicIPv4Addr]: {
                // we're doing special validation below
                ...createDefaultFormFieldMeta(nic?.internal_ip || '', [])
            },
            [ServerFormKeys.serverNicIpAliases]: {
                ...createDefaultFormFieldMeta(nic?.ip_aliases?.join(',') || '', [serverNetworkIPAliasesValidator])
            },
            [ServerFormKeys.serverNicEnableExternalNat]: {
                ...createDefaultFormFieldMeta(nic?.external_nat || false, [])
            },
            [ServerFormKeys.serverNicExternalIpName]: {
                ...createDefaultFormFieldMeta(nic?.external_ip_name || '', [])
            },
            [ServerFormKeys.serverEnableDirectConnections]: {
                ...createDefaultFormFieldMeta(nic?.direct_connect || false, [])
            },
        }
    }

    const removeServer = (formIndex: number) => {
        const copy = [...forms];
        copy.splice(formIndex, 1);
        setForms(copy);
    }

    const addServer = () => {
        const newServer = createServer()

        setForms([
            ...forms,
            newServer
        ]);
    }


    const isEmpty = () => {
        return forms.length == 0;
    }

    const validateFormField = (key: any, formField: IServerFormField, thisForm: IServerForm, serverIdx: number, nicIdx: number): void => {
        formField.error = null;
        for (const validatorFn of formField.validators) {
            formField.error = validatorFn(formField.value, key, thisForm, forms, serverIdx, nicIdx)
            if (formField.error !== null)
                break;
        }
    }


    const handleServerValueChange = (key: keyof IServerForm, value: any, idx: number) => {
        if (key !== ServerFormKeys.serverNetworks) {
            const copyOfForms = [...forms];
            const copy = {
                ...copyOfForms[idx],
                [key]: {
                    ...copyOfForms[idx][key],
                    value: value
                }
            }

            // A WireGuard next-hop VM must be shared and have GCE IP forwarding.
            if (key === ServerFormKeys.serverSettingWireGuardGateway && value) {
                copy[ServerFormKeys.serverSettingCommunity] = {
                    ...copy[ServerFormKeys.serverSettingCommunity],
                    value: true,
                };
                copy[ServerFormKeys.serverSettingCanIpForward] = {
                    ...copy[ServerFormKeys.serverSettingCanIpForward],
                    value: true,
                };
            }

            // Nested guest connections belong to the image they were generated from; a different image
            // falls back to its own connections. Same-value selects (the table re-matching on load) keep them.
            if (key === ServerFormKeys.serverBaseImage && value !== copyOfForms[idx][key].value) {
                copy[ServerFormKeys.serverHumanInteraction] = {
                    ...copy[ServerFormKeys.serverHumanInteraction],
                    value: null,
                };
            }

            validateFormField(key, copy[key], forms[idx], idx, -1);
            copyOfForms[idx] = copy;
            setForms(copyOfForms)
        }
    }


    const handleNicValueChange = (key: keyof IServerFormNetworks, value: any, serverIdx: number, nicIdx: number) => {
        const copyOfForms = [...forms];
        const copy = {
            ...copyOfForms[serverIdx],
            [ServerFormKeys.serverNetworks]: [
                ...copyOfForms[serverIdx][ServerFormKeys.serverNetworks],
            ]
        }

        const copyOfNic: IServerFormNetworks = {
            ...copy[ServerFormKeys.serverNetworks][nicIdx],
            [key]: {
                ...copy[ServerFormKeys.serverNetworks][nicIdx][key],
                value: value
            }
        }

        // Direct Connections require External NAT
        if (key === ServerFormKeys.serverEnableDirectConnections) {
            copyOfNic[ServerFormKeys.serverNicEnableExternalNat] = {
                ...copyOfNic[ServerFormKeys.serverNicEnableExternalNat],
                value: true
            }
        }

        if (shouldValidateNicField(key)) {
            validateFormField(key, copyOfNic[key] as IServerFormField, forms[serverIdx], serverIdx, nicIdx);
        }


        copy[ServerFormKeys.serverNetworks][nicIdx] = copyOfNic;
        copyOfForms[serverIdx] = copy;
        setForms(copyOfForms)
    }


    const addNic = (serverIdx: number) => {
        const copyOfForms = [...forms];

        const newNic = createNetworkNicForm();
        copyOfForms[serverIdx] = {
            ...forms[serverIdx],
            [ServerFormKeys.serverNetworks]: [
                ...forms[serverIdx][ServerFormKeys.serverNetworks],
                newNic
            ]
        };

        const nicIdx = copyOfForms[serverIdx][ServerFormKeys.serverNetworks].length - 1;
        validateNic(newNic, serverIdx, nicIdx, copyOfForms[serverIdx])
        setForms(copyOfForms);
    }


    const validateNic = (nic: IServerFormNetworks, serverIdx: number, nicIdx: number, form: IServerForm) => {
        for (const [key, field] of Object.entries(nic)) {
            if (shouldValidateNicField(parseInt(key))) {
                validateFormField(key, field, forms[serverIdx], serverIdx, nicIdx);
            }
        }
    }


    const shouldValidateNicField = (key: ServerFormKeys): boolean => {
        // These fields are getting validated in validateNetworkAndServerNics
        const fieldsValidatedByBigValidator = [ServerFormKeys.serverNicIPv4Addr, ServerFormKeys.serverNicNetwork]
        return !fieldsValidatedByBigValidator.includes(key);
    }

    const removeNic = (serverIdx: number, nicIdx: number) => {
        const copyOfForms = [...forms];

        copyOfForms[serverIdx] = {
            ...forms[serverIdx],
            [ServerFormKeys.serverNetworks]:
                forms[serverIdx][ServerFormKeys.serverNetworks]
                    .filter((v, idx) => idx !== nicIdx)
        };

        setForms(copyOfForms);
    }


    const getField = (key: (keyof IServerForm | keyof IServerFormNetworks), serverIdx: number, nicIndex: number = -1): IServerFormField => {
        const level: IServerForm = forms[serverIdx];

        if (nicIndex >= 0) {
            return level[ServerFormKeys.serverNetworks][nicIndex][key as keyof IServerFormNetworks] as IServerFormField;
        }

        return level[key as keyof IServerForm] as IServerFormField;
    }


    const doesServerNetworkHaveErrors = (serverIndex: number): boolean => {
        const serverNetworks: IServerFormNetworks[] = forms[serverIndex][ServerFormKeys.serverNetworks];

        for (const nic of serverNetworks) {
            if (doesNicHaveErrors(nic)) {
                return true;
            }
        }

        return false;
    }


    const doesNicHaveErrors = (nic: IServerFormNetworks) => {
        for (const formField of Object.values(nic)) {
            if (!!formField.error) {
                return true;
            }
        }

        return false;
    }


    const createDefaultFormFieldMeta = (defaultValue: any, validators: IServerValidationFn[] = []): IServerFormField => ({
        value: defaultValue,
        error: null,
        initialized: false,
        validators: validators
    });


    const serverNameValidator = (v: string, k: keyof IServerForm, form: IServerForm, forms: IServerForm[], formIndex: number, nicIndex: number): string | null => {
        const pattern = /^[a-z](?!.*-$)[a-z0-9-]{0,51}$/;
        if (v?.trim() !== "")
            return pattern.test(v) ? null : "Name must start with a lowercase letter, can contain lowercase letters, numbers, and hyphens, must not end with a hyphen, and can be up to 52 characters long"

        return null;
    }

    const serverNetworkIPAliasesValidator = (v: string, k: keyof IServerForm, form: IServerForm, forms: IServerForm[], formIndex: number, nicIndex: number): string | null => {
        const addresses = v.replace(/\s/g, "").split(',');
        const processedAddresses: string[] = [];
        for (let addr of addresses) {
            let error;
            if ((error = ipAddressValidator(addr, k, form, forms, formIndex, nicIndex)) !== null) {
                return error;
            }
            if (processedAddresses.includes(addr)) {
                return 'No duplicates allowed!'
            }

            processedAddresses.push(addr)
        }

        return null;
    }

    const requiredValidator = (value: any, k: keyof IServerForm, form: IServerForm, forms: IServerForm[], formIndex: number, nicIndex: number): string | null => {
        if (!(!!value)) {
            return 'Required';
        }

        return null;
    }

    const ipAddressValidator = (v: string, k: keyof IServerForm, form: IServerForm, forms: IServerForm[], formIndex: number, nicIndex: number): string | null => {
        const pattern = /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;
        if (v?.trim() !== "")
            return pattern.test(v) ? null : "Invalid IPv4 Address: " + v

        return null;
    }


    /**
     *
     * @param networkLookup Network Form Network -> Network Form Subnet,
     * @param network Server Network Name
     * @param ipAddress Server Network IP Address
     * @param allServerIPs
     */
    const serverNICValidator = (subnet: string, ipAddress: string, allServerIPs: string[], allowDynamicAddress = false): string | null => {
        if (allowDynamicAddress && !ipAddress?.trim()) {
            return null;
        }
        const hasDuplicates = () => {
            if (allServerIPs.includes(ipAddress)) {
                return `Address ${ipAddress} is already in use by another server or this server!`;
            }

            return null;
        }

        const isInSubnet = (ip: string, subnet: string) => {
            const ipToInteger = (ip: string) => ip.split('.').reduce((acc, octet) => (acc << 8) + parseInt(octet, 10), 0);
            const [subnetIP, maskLength] = subnet.split('/');
            const ipInteger = ipToInteger(ip);
            const subnetInteger = ipToInteger(subnetIP);
            const mask = ~((1 << (32 - parseInt(maskLength))) - 1); // Ensure mask length is parsed as an integer

            if ((ipInteger & mask) === (subnetInteger & mask)) {
                return null;
            }

            return `The IP address must be within the selected subnet: ${subnet}`
        }

        let error
        if ((error = hasDuplicates()) !== null) {
            return error;
        } else if ((error = ipAddressValidator(ipAddress, ServerFormKeys.serverNicIPv4Addr as keyof IServerForm, {} as IServerForm, [], -1, -1)) !== null) {
            return error;
        } else if ((error = isInSubnet(ipAddress, subnet)) !== null) {
            return error;
        }

        return null;
    }

    const validateNetworkAndServerNics = (
        networkLookup: Record<string, SubNetwork[]>,
        isCommunityBuild = false
    ): void => {
        // todo - this could be enhanced by introducing a debouncer on these fields
        // tread lightly... max depth can happen in here....
        let wasChanged = false;
        const serverForms = [...forms];
        const ipsInUse: string[] = [];
        for (const serverFormIndex in serverForms) {
            const copyOfServerForm: IServerForm = {...serverForms[serverFormIndex]};
            const allowDynamicAddress = isCommunityBuild &&
                !copyOfServerForm[ServerFormKeys.serverSettingCommunity].value;
            for (const nicIdx in copyOfServerForm[ServerFormKeys.serverNetworks]) {
                const copyOfNic = {...copyOfServerForm[ServerFormKeys.serverNetworks][nicIdx]}

                const networkField = copyOfNic[ServerFormKeys.serverNicNetwork];
                const ipField = copyOfNic[ServerFormKeys.serverNicIPv4Addr];

                const subnets = Object.hasOwn(networkLookup, networkField.value) ? networkLookup[networkField.value] : [];
                const original = networkField.extra as Nic | null;
                const subnetName = original?.network === networkField.value ? original?.subnet_name : "default";
                const subnet = subnets.find(item => item.name === subnetName) ?? subnets[0];
                const networkFieldError = subnet ? null : "Network is not defined in Networks";
                const ipFieldError = subnet ? serverNICValidator(subnet.ip_subnet, ipField.value, ipsInUse, allowDynamicAddress) : null;

                if (networkFieldError != networkField.error || ipFieldError != ipField.error) {
                    networkField.error = networkFieldError;
                    ipField.error = ipFieldError
                    wasChanged = true;
                }

                if (ipField.value) {
                    ipsInUse.push(ipField.value);
                }
            }
        }

        wasChanged && setForms(serverForms);
    }


    const render = (images: AgogeImage[]): Server[] => {
        const serverValues: Server[] = [];
        for (const form of forms!) {
            const previous = form[ServerFormKeys.serverName].extra as Server | null;
            const imageName = form[ServerFormKeys.serverBaseImage].value;
            const sameImage = imageName === previous?.image;
            const image = images.find(img => img.image === imageName);
            const configuredTags = form[ServerFormKeys.serverSettingTags].value;
            const parsedTags = Array.isArray(configuredTags)
                ? configuredTags
                : String(configuredTags || '').split(',').map(tag => tag.trim()).filter(Boolean);
            const tags = Array.from(new Set([...(sameImage ? [] : image?.tags ?? []), ...parsedTags]));
            if (form[ServerFormKeys.serverSettingDeny].value) tags.push("deny-outbound");
            const serverValue: Server = {
                ...previous,
                name: form[ServerFormKeys.serverName].value,
                image: imageName,
                hidden: form[ServerFormKeys.serverSettingHide].value,
                community_server: form[ServerFormKeys.serverSettingCommunity].value,
                wireguard_gateway: form[ServerFormKeys.serverSettingWireGuardGateway].value,
                deny_outbound: form[ServerFormKeys.serverSettingDeny].value,
                disk_size: form[ServerFormKeys.serverSettingsDiskSizeGb].value,
                details: (sameImage && previous?.details) || {
                    description: image?.description || '',
                    os: image?.os || '',
                    labels: image?.labels || []
                },
                tags,
                can_ip_forward: form[ServerFormKeys.serverSettingCanIpForward].value,
                startup_script: form[ServerFormKeys.serverStartupScript].value || null,
                routes: form[ServerFormKeys.serverRoutes].value || undefined,
                machine_type: form[ServerFormKeys.serverSettingsMachineType].value || image?.machine_type,
                human_interaction: form[ServerFormKeys.serverHumanInteraction]?.value
                    ?? (sameImage ? previous?.human_interaction : image?.human_interaction) ?? [],
                nics: [],
            };

            for (const nic of form[ServerFormKeys.serverNetworks]) {
                const network = nic[ServerFormKeys.serverNicNetwork].value;
                const previous = nic[ServerFormKeys.serverNicNetwork].extra as Nic | null;
                const aliases = nic[ServerFormKeys.serverNicIpAliases].value;
                serverValue.nics!.push(
                    {
                        ...previous,
                        network,
                        internal_ip: nic[ServerFormKeys.serverNicIPv4Addr].value || null,
                        subnet_name: previous?.network === network ? previous?.subnet_name : "default",
                        external_nat: nic[ServerFormKeys.serverNicEnableExternalNat].value,
                        external_ip_name: nic[ServerFormKeys.serverNicExternalIpName].value || null,
                        ip_aliases: Array.isArray(aliases) ? aliases : String(aliases || "").split(",").map(alias => alias.trim()).filter(Boolean),
                        direct_connect: nic[ServerFormKeys.serverEnableDirectConnections].value
                    }
                )
            }

            serverValues.push(serverValue);
        }

        return serverValues;
    }


    const doesServerHaveErrors = (serverIdx: number): boolean => {
        return (
            doesServerNetworkHaveErrors(serverIdx) ||
            Object.values(forms[serverIdx]).some((f) => 'error' in f && f.error)
        );
    };

    const hasErrors = () => {
        return forms.some((_, i) => doesServerHaveErrors(i));
    };

    return {
        forms,
        handleInitialization,
        addServer,
        removeServer,
        addNic,
        removeNic,
        handleNicValueChange,
        handleServerValueChange,
        isEmpty,
        getField,
        doesServerHaveErrors,
        doesServerNetworkHaveErrors,
        doesNicHaveErrors,
        validateNetworkAndServerNics,
        render,
        hasErrors
    }
}
