import {URL_SPEC_API_EDIT_ITEM} from "../../router/urls";
import formatString from "../../utilities/formatString";
import {apiService} from "../api-request.service";
import type {AssessmentHttpCheck} from "./specificationEdit.model";

export interface AssessmentTestWorkout {
    id: string;
    name: string;
    servers: string[];
}

export interface AssessmentTestResult {
    status: "passed" | "failed" | "unavailable";
    observation?: {status_code?: number | null};
    message: string;
}

const editPath = (editId: string) => formatString(URL_SPEC_API_EDIT_ITEM, {ITEM_ID: editId}, true);

export const assessmentChecksService = {
    generate: (editId: string, target: {server: string; image: string; objective: string}) =>
        apiService.post<AssessmentHttpCheck>(`${editPath(editId)}assessment/generate/`, {...target, confirm_ai_generation: true}),
    listTestWorkouts: (editId: string) =>
        apiService.get<AssessmentTestWorkout[]>(`${editPath(editId)}assessment-checks/test-workouts/`),
    test: (editId: string, workoutId: string, check: AssessmentHttpCheck) =>
        apiService.post<AssessmentTestResult>(`${editPath(editId)}assessment-checks/test/`, {workout_id: workoutId, check}),
};
