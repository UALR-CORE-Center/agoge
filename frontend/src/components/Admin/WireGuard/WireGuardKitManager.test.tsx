// @vitest-environment jsdom
import React from "react";
import "@testing-library/jest-dom/vitest";
import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import {cleanup, fireEvent, render, screen, waitFor} from "@testing-library/react";
import {WireGuardRemotePeerManager} from "./WireGuardKitManager";
import {wireguardService} from "../../../services/WireGuard/wireguard.service";

vi.mock("../../../services/WireGuard/wireguard.service", () => ({
    wireguardService: {listRemotePeers: vi.fn(), enrollRemotePeer: vi.fn(), updateRemotePeer: vi.fn()},
}));
vi.mock("../../../hooks/useClipboard", () => ({useClipboard: () => ({copy: vi.fn()})}));

describe("remote peer enrollment", () => {
    beforeEach(() => {
        vi.resetAllMocks();
        vi.mocked(wireguardService.listRemotePeers).mockResolvedValue([]);
    });
    afterEach(cleanup);

    it.each([false, true])("registers only public material and forgets the enrollment token (hub %s)", async viaHub => {
        const peer = {...(viaHub ? {hub_port: 52045, hub_public_key: "hub-key"} : {}), id: "remote-lab-01", device_id: "pi-01", remote_network_cidr: "172.30.0.0/24",
            peer_public_key: "public-key", authorized_instructors: ["teacher@example.edu", "other@example.edu"], enabled: true};
        vi.mocked(wireguardService.enrollRemotePeer).mockResolvedValue({remote_peer: peer, enrollment_token: "one-time-secret"});
        render(<WireGuardRemotePeerManager />);
        await screen.findByText("No remote peers have been registered.");
        fireEvent.change(screen.getByLabelText(/Remote peer ID/), {target: {value: peer.id}});
        fireEvent.change(screen.getByLabelText(/Remote device identity/), {target: {value: peer.device_id}});
        fireEvent.change(screen.getByLabelText(/Remote LAN \(IPv4 CIDR\)/), {target: {value: peer.remote_network_cidr}});
        fireEvent.change(screen.getByLabelText(/Remote peer WireGuard public key/), {target: {value: peer.peer_public_key}});
        fireEvent.change(screen.getByLabelText(/Authorized instructor emails/), {target: {value: "teacher@example.edu,\nother@example.edu"}});
        if (viaHub) {
            fireEvent.click(screen.getByRole("checkbox", {name: /Connect through/}));
            fireEvent.change(screen.getByLabelText(/Assigned hub UDP port/), {target: {value: "52045"}});
            fireEvent.change(screen.getByLabelText(/Hub WireGuard public key/), {target: {value: "hub-key"}});
        }
        fireEvent.click(screen.getByRole("button", {name: "Register remote peer"}));
        const {enabled, ...request} = peer;
        await waitFor(() => expect(wireguardService.enrollRemotePeer).toHaveBeenCalledWith(request));
        expect(await screen.findByLabelText("One-time enrollment token")).toHaveValue("one-time-secret");
        expect(screen.getByText("Remote LAN (IPv4 CIDR): 172.30.0.0/24")).toBeInTheDocument();
        expect(screen.getByRole("button", {name: "Register remote peer"})).toBeDisabled();
        fireEvent.click(screen.getByRole("button", {name: "I saved the token"}));
        expect(screen.queryByDisplayValue("one-time-secret")).not.toBeInTheDocument();
        expect(screen.getByRole("button", {name: "Register remote peer"})).toBeEnabled();
    });

    it("keeps a rejected remote LAN editable and presents the server's validation message", async () => {
        vi.mocked(wireguardService.enrollRemotePeer).mockRejectedValue(new Error("Remote LAN must be a private IPv4 CIDR."));
        render(<WireGuardRemotePeerManager />);
        await screen.findByText("No remote peers have been registered.");
        fireEvent.change(screen.getByLabelText(/Remote peer ID/), {target: {value: "remote-lab-01"}});
        fireEvent.change(screen.getByLabelText(/Remote device identity/), {target: {value: "router-01"}});
        fireEvent.change(screen.getByLabelText(/Remote LAN \(IPv4 CIDR\)/), {target: {value: "8.8.8.0/24"}});
        fireEvent.change(screen.getByLabelText(/Remote peer WireGuard public key/), {target: {value: "public-key"}});
        fireEvent.change(screen.getByLabelText(/Authorized instructor emails/), {target: {value: "teacher@example.edu"}});
        fireEvent.click(screen.getByRole("button", {name: "Register remote peer"}));
        expect(await screen.findByRole("alert")).toHaveTextContent("Remote LAN must be a private IPv4 CIDR.");
        expect(screen.getByLabelText(/Remote LAN \(IPv4 CIDR\)/)).toHaveValue("8.8.8.0/24");
        expect(screen.queryByLabelText("One-time enrollment token")).not.toBeInTheDocument();
    });

    it("edits a named remote lab without re-enrolling the device or exposing another token", async () => {
        const peer = {id: "remote-lab-01", name: "Pump station", description: "Training skid", device_id: "pi-01",
            remote_network_cidr: "192.168.50.0/24", peer_public_key: "public", authorized_instructors: ["teacher@example.edu"], enabled: true};
        vi.mocked(wireguardService.listRemotePeers).mockResolvedValue([peer]);
        vi.mocked(wireguardService.updateRemotePeer).mockResolvedValue({...peer, name: "Water lab"});
        render(<WireGuardRemotePeerManager />);
        fireEvent.click(await screen.findByRole("button", {name: "Edit remote lab Pump station"}));
        expect(screen.getByLabelText(/Remote peer ID/)).toBeDisabled();
        expect(screen.getByLabelText(/Remote device identity/)).toBeDisabled();
        fireEvent.change(screen.getByLabelText("Remote lab name"), {target: {value: "Water lab"}});
        fireEvent.click(screen.getByRole("button", {name: "Save remote lab"}));
        await waitFor(() => expect(wireguardService.updateRemotePeer).toHaveBeenCalledWith(peer.id, expect.objectContaining({name: "Water lab"})));
        expect(await screen.findByText(/Water lab — remote-lab-01/)).toBeInTheDocument();
        expect(wireguardService.enrollRemotePeer).not.toHaveBeenCalled();
        expect(screen.queryByLabelText("One-time enrollment token")).not.toBeInTheDocument();
    });

    it("protects the registered network and key while a remote lab is assigned", async () => {
        const peer = {id: "remote-lab-01", device_id: "pi-01", remote_network_cidr: "192.168.50.0/24",
            peer_public_key: "public", authorized_instructors: ["teacher@example.edu"], enabled: true, assigned_unit_id: "abcdefghij",
            hub_port: 52027, hub_public_key: "hub-key"};
        vi.mocked(wireguardService.listRemotePeers).mockResolvedValue([peer]);
        render(<WireGuardRemotePeerManager />);
        fireEvent.click(await screen.findByRole("button", {name: "Edit remote lab remote-lab-01"}));
        expect(screen.getByLabelText(/Remote LAN \(IPv4 CIDR\)/)).toBeDisabled();
        expect(screen.getByLabelText(/Remote peer WireGuard public key/)).toBeDisabled();
        expect(screen.getByLabelText(/Authorized instructor emails/)).toBeDisabled();
        expect(screen.getByRole("checkbox", {name: "Remote lab enabled"})).toBeDisabled();
        expect(screen.getByText(/Change that lab's remote connection settings/)).toBeInTheDocument();
        expect(screen.getByRole("checkbox", {name: /Connect through/})).toBeDisabled();
        expect(screen.getByLabelText(/Assigned hub UDP port/)).toBeDisabled();
        expect(screen.getByLabelText(/Hub WireGuard public key/)).toBeDisabled();
        vi.mocked(wireguardService.updateRemotePeer).mockResolvedValue({...peer, name: "Station"});
        fireEvent.change(screen.getByLabelText("Remote lab name"), {target: {value: "Station"}});
        fireEvent.click(screen.getByRole("button", {name: "Save remote lab"}));
        await waitFor(() => expect(wireguardService.updateRemotePeer).toHaveBeenCalledWith(peer.id,
            {name: "Station", description: ""}));
    });

    it("saves both hub settings together and explicitly clears them when switching to direct", async () => {
        const peer = {id: "station", name: "Station", device_id: "router", remote_network_cidr: "192.168.50.0/24",
            peer_public_key: "public", authorized_instructors: ["teacher@example.edu"], enabled: true};
        const link = {hub_port: 52037, hub_public_key: "public-hub-key"};
        vi.mocked(wireguardService.listRemotePeers).mockResolvedValue([peer]);
        vi.mocked(wireguardService.updateRemotePeer).mockResolvedValueOnce({...peer, ...link}).mockResolvedValueOnce(peer);
        render(<WireGuardRemotePeerManager />);
        fireEvent.click(await screen.findByRole("button", {name: "Edit remote lab Station"}));
        fireEvent.click(screen.getByRole("checkbox", {name: /Connect through/}));
        fireEvent.change(screen.getByLabelText(/Assigned hub UDP port/), {target: {value: "52037"}});
        expect(screen.getByText(/wg.agoge-labs.com:52037/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", {name: "Save remote lab"}));
        expect(wireguardService.updateRemotePeer).not.toHaveBeenCalled();
        fireEvent.change(screen.getByLabelText(/Hub WireGuard public key/), {target: {value: link.hub_public_key}});
        fireEvent.click(screen.getByRole("button", {name: "Save remote lab"}));
        await waitFor(() => expect(wireguardService.updateRemotePeer).toHaveBeenCalledWith(peer.id, expect.objectContaining(link)));
        await screen.findByText("Shared hub · wg.agoge-labs.com:52037");
        fireEvent.click(screen.getByRole("button", {name: "Edit remote lab Station"}));
        expect(screen.getByLabelText(/Assigned hub UDP port/)).toHaveValue(52037);
        fireEvent.click(screen.getByRole("checkbox", {name: /Connect through/}));
        fireEvent.click(screen.getByRole("button", {name: "Save remote lab"}));
        await waitFor(() => expect(wireguardService.updateRemotePeer).toHaveBeenLastCalledWith(peer.id,
            expect.objectContaining({hub_port: null, hub_public_key: null})));
    });
});
