// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, render, screen} from '@testing-library/react';
import {afterEach, describe, expect, it} from 'vitest';
import type {AgogeImage} from '../../../services/Server/image.model';
import {ImageStates, ServerStates} from '../../../types/AgogeStates';
import {canRetryImageCleanup, describeImageWorkflow, ImageWorkflowStatus} from './ImageWorkflowStatus';

const image = (overrides: Partial<AgogeImage> = {}) => ({
    name: 'lab-web', state: ServerStates.START, status: ImageStates.CHECKED_IN, image_exists: true, ...overrides,
}) as AgogeImage;

const received = '2026-12-02T21:40:00Z';

afterEach(cleanup);

describe('server image workflow status', () => {
    it('shows the animated server indicator until checkout finishes', () => {
        const {rerender} = render(<ImageWorkflowStatus image={image()} pendingAction="checkOut" />);
        expect(screen.getByTestId('DnsOutlinedIcon')).toBeInTheDocument();
        rerender(<ImageWorkflowStatus image={image({state: ServerStates.STARTING,
            image_operation: {action: 'check_out', phase: 'provisioning', updated_at: received}})} />);
        expect(screen.getByRole('status')).toHaveTextContent('Starting the working server');
        expect(screen.getByTestId('DnsOutlinedIcon')).toBeInTheDocument();
        rerender(<ImageWorkflowStatus image={image({state: ServerStates.RUNNING, status: ImageStates.CHECKED_OUT})} />);
        expect(screen.queryByTestId('DnsOutlinedIcon')).not.toBeInTheDocument();
    });

    it('uses the persisted check-in stage even after the working server stops', () => {
        render(<ImageWorkflowStatus image={image({state: ServerStates.STOPPED, status: ImageStates.CHECKED_OUT,
            image_operation: {action: 'check_in', phase: 'snapshotting', updated_at: received}})} />);
        expect(screen.getByRole('status')).toHaveTextContent('Taking a disk snapshot');
        expect(screen.getByRole('progressbar', {name: /lab-web/})).toHaveAttribute('aria-valuetext', 'Step 2 of 6');
    });

    it('keeps cleanup visible once the reusable image is checked in', () => {
        expect(describeImageWorkflow(image({image_operation: {action: 'check_in', phase: 'cleaning_up',
            updated_at: new Date().toISOString()}})))
            .toMatchObject({label: 'Removing the working server', busy: true});
        expect(describeImageWorkflow(image())).toMatchObject({label: 'Checked in', busy: false});
    });

    it('allows cleanup to be retried after the worker time limit', () => {
        const needsCleanup = image({image_operation: {action: 'check_in', phase: 'cleaning_up',
            updated_at: new Date(Date.now() - 11 * 60 * 1000).toISOString()}});
        expect(canRetryImageCleanup(needsCleanup)).toBe(true);
        expect(describeImageWorkflow(needsCleanup)).toMatchObject({busy: false, tone: 'warning'});
        expect(describeImageWorkflow(needsCleanup, 'cancel')).toMatchObject({label: 'Cleanup requested', busy: true});
    });

    it('distinguishes a queued request from a confirmed start', () => {
        expect(describeImageWorkflow(image({state: ServerStates.STOPPED, status: ImageStates.CHECKED_OUT}), 'start'))
            .toMatchObject({label: 'Start requested', busy: true});
        expect(describeImageWorkflow(image({state: ServerStates.STARTING, status: ImageStates.CHECKED_OUT}), 'start'))
            .toMatchObject({label: 'Starting the working server', busy: true});
    });

    it('shows connection readiness once checkout, server power and connection details are available', () => {
        const running = {state: ServerStates.RUNNING, status: ImageStates.CHECKED_OUT,
            human_interaction: [{protocol: 'ssh'}] as AgogeImage['human_interaction']};
        expect(describeImageWorkflow(image(running))).toMatchObject({label: 'Working server running'});
        expect(describeImageWorkflow(image({...running, dns_record: 'web.example.edu'})))
            .toMatchObject({label: 'Ready to connect', busy: false});
    });

    it('shows a failed operation with its message and releases the progress bar', () => {
        render(<ImageWorkflowStatus image={image({status: ImageStates.CHECKED_OUT, image_operation: {action: 'check_in', phase: 'failed',
            updated_at: received, message: 'Snapshot creation failed. Check in again to retry.'}})} />);
        expect(screen.getByRole('status')).toHaveTextContent('Check-in failed');
        expect(screen.getByRole('status')).toHaveTextContent('Snapshot creation failed.');
        expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    });
});
