// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {afterEach, expect, it} from 'vitest';
import type {WorkoutFull, WorkoutTopologyNode} from '../../services/Workout/workout.model';
import {WorkoutStates} from '../../types/AgogeStates';
import WorkoutLabMap from './WorkoutLabMap';

const workoutId = 'abcdefabcd';
const full = (overrides: Partial<WorkoutFull> = {}): WorkoutFull => ({
    workout: {id: workoutId, state: String(WorkoutStates.RUNNING)} as WorkoutFull['workout'],
    servers: [{name: 'linux'}, {name: 'windows'}],
    ...overrides,
});

const device = (name: string, protocol: 'ssh' | 'rdp', index: number): WorkoutTopologyNode => ({
    id: name, label: name, kind: 'server', group: 'cloud', scope: 'workout', addresses: [],
    server_name: name, connections: [{protocol, index}],
});

afterEach(cleanup);

it('launches the selected server using its assigned proxy index', () => {
    render(<WorkoutLabMap workoutFull={full({topology: {nodes: [device('linux', 'ssh', 4), device('windows', 'rdp', 11)], edges: []}})} />);

    fireEvent.click(screen.getByRole('button', {name: 'windows'}));
    const launch = screen.getByRole('link', {name: 'Open desktop'});
    expect(launch.getAttribute('href')).toMatch(new RegExp(`/student/workout/${workoutId}/guacamole/11$`));
    expect(launch.getAttribute('target')).toBe('_blank');
    expect(screen.queryByRole('link', {name: 'Open terminal'})).toBeNull();
});

it('disables browser launch for a stopped device in a running workout', () => {
    const windows = {...device('windows', 'rdp', 11), state: 'stopped'};
    render(<WorkoutLabMap workoutFull={full({topology: {nodes: [windows], edges: []}})} />);

    expect(screen.queryByRole('link', {name: 'Open desktop'})).toBeNull();
    expect((screen.getByRole('button', {name: 'Open desktop'}) as HTMLButtonElement).disabled).toBe(true);
});

it('omits hidden and proxy nodes from the older API device fallback', () => {
    render(<WorkoutLabMap workoutFull={full({servers: [
        {name: 'student-linux'},
        {name: 'instructor-console', hidden: true},
        {name: `${workoutId}-display-guacamole`},
        {name: 'shared-proxy', community_proxy: true},
    ]})} />);

    expect(screen.getByRole('button', {name: 'student-linux'})).toBeTruthy();
    expect(screen.queryByRole('button', {name: /instructor-console|guacamole|shared-proxy/})).toBeNull();
    expect(screen.queryByRole('link', {name: /Open (terminal|desktop)/})).toBeNull();
});

it('keeps web application access when the workout has no visible nodes', () => {
    const workoutFull = full({topology: {nodes: [], edges: []}});
    workoutFull.workout.web_applications = [{name: 'Dashboard', url: 'https://lab.example.edu'}];
    render(<WorkoutLabMap workoutFull={workoutFull} />);

    expect(screen.queryByRole('heading', {name: 'Lab map'})).toBeNull();
    expect(screen.getByRole('link', {name: 'Dashboard'}).getAttribute('href')).toBe('https://lab.example.edu');
});
