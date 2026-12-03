import {URL_ADMIN_API_PROJECT_BASE} from "../../router/urls";
import {apiService} from "../api-request.service";

export interface AiUsageCounts {
    requests: number;
    succeeded: number;
    refused: number;
    failed: number;
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    requests_without_token_usage: number;
}

export interface AiUsageReport {
    date_from: string;
    date_to: string;
    totals: AiUsageCounts;
    breakdown: (AiUsageCounts & {feature: string; model: string})[];
}

export const aiUsageService = {
    getReport: (days: number) => apiService.get<AiUsageReport>(`${URL_ADMIN_API_PROJECT_BASE}ai-usage/`, {days}),
};
