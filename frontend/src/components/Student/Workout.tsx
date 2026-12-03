import KeyboardTabIcon from '@mui/icons-material/KeyboardTab';
import { Box, Skeleton, Button } from "@mui/material";
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from "react-router-dom";
import {useAccessConfiguration} from "../../hooks/useAccessConfiguration";
import {useUserIp} from "../../hooks/userIp";
import {URL_ERROR} from "../../router/urls";
import { WorkoutFull } from "../../services/Workout/workout.model";
import { workoutService } from "../../services/Workout/workout.service";
import {WorkoutStates} from "../../types/AgogeStates";
import HttpError from "../Common/Errors/HttpError";
import {InfoCard} from "../Common/InfoCard/InfoCard";
import TimerBox from "../Common/Timer";
import ChallengeList from "./Ctf/ChallengeList";
import CtfBanner from "./Ctf/CtfBanner";
import FlagSubmitCard from "./Ctf/FlagSubmitCard";
import {useCtfBoard} from "./Ctf/useCtfBoard";
import WorkoutAssessment from "./WorkoutAssessment";
import WorkoutLabMap from "./WorkoutLabMap";

const StudentWorkout: React.FC = () => {
    const { build_id } = useParams<{ build_id: string }>();
    const [loadedWorkout, setLoadedWorkout] = useState<WorkoutFull | null>(null);
    const [showAssessment, setShowAssessment] = useState(false);
    const workoutFull = loadedWorkout && loadedWorkout.workout.id === build_id ? loadedWorkout : null;
    const questions = workoutFull?.workout.assessment?.questions;
    const hasAssessment = Array.isArray(questions) && questions.length > 0;
    const assessmentOpen = hasAssessment && showAssessment;
    const hasServers = !!workoutFull?.servers?.length;
    const userIp = useUserIp();
    const state = String(workoutFull?.workout.state);
    const safeToConfigure = !!userIp && !!workoutFull
        && (state === String(WorkoutStates.READY) || state === String(WorkoutStates.RUNNING))
        && !workoutFull.workout.student_external_ip_addresses?.includes(userIp);
    // Sites using IP-based access still authorize direct student connections in the background.
    useAccessConfiguration(String(build_id), userIp, safeToConfigure);
    // Its own 15 s poll, independent of the workout poll below; one request only when the workout is not in a CTF.
    const {board, refresh: refreshBoard} = useCtfBoard(String(build_id));
    const navigate = useNavigate();

    const workoutRef = useRef<HTMLDivElement>(null);
    const assessmentRef = useRef<HTMLDivElement>(null);

    const handleError = useCallback(
        (error: HttpError) => {
            if ([404].includes(error.status)) {
                navigate(URL_ERROR, {
                    state: {
                        status: error.status,
                        message: error.message || "An error occurred",
                    },
                });
            } else {
                navigate(URL_ERROR, {
                    state: {
                        status: 500,
                        message: "Something went wrong!",
                    },
                });
            }
        },
        [navigate]
    );

    useEffect(() => {
        let active = true;
        const fetchWorkout = async () => {
            try {
                const fetchedWorkout = await workoutService.get_full(String(build_id));
                if (active) setLoadedWorkout(fetchedWorkout);
            } catch (error) {
                if (active) handleError(error as HttpError);
            }
        };
        void fetchWorkout();
        const intervalId = setInterval(fetchWorkout, hasServers ? 3500 : 60000);
        return () => {
            active = false;
            clearInterval(intervalId);
        };
    }, [build_id, handleError, hasServers]);

    useEffect(() => setShowAssessment(false), [build_id]);

    return (
        <Box
            id="homePage"
            aria-label="Student Workout"
            sx={{
                height: '100%',
                display: 'flex',
                width: '100%',
                flexDirection: { xs: 'column', md: 'row' },
                justifyContent: 'center',
                alignItems: { xs: 'stretch', md: 'start' },
                minWidth: 0,
            }}
        >
            <Box
                component="aside"
                aria-label="Workout session controls"
                sx={{
                    width: { xs: '100%', md: '25%' },
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    mr: { xs: 0, md: 4 },
                    mb: { xs: 3, md: 0 },
                }}
            >
                {/* Rendered only for an enrolled workout; independent of the workout load so it never waits on it. */}
                {board && <CtfBanner board={board} />}
                {!workoutFull ? (
                    <Skeleton variant="rectangular" width="100%" height={150} animation="wave" />
                ) : (
                    <Box component="section" aria-label="session" sx={{ width: '100%' }}>
                        <TimerBox
                            type="workout"
                            build_id={String(build_id)}
                            workoutData={workoutFull.workout}
                            expires={workoutFull.workout.expires || null}
                        />

                        {board && (
                            <FlagSubmitCard workoutId={String(build_id)} board={board} onSubmitted={refreshBoard} />
                        )}

                        {hasAssessment && <Box component="nav" aria-label="Assessment navigation">
                            <Button
                                variant="outlined"
                                onClick={() => {
                                    setShowAssessment(!assessmentOpen);
                                    requestAnimationFrame(() => {
                                        (assessmentOpen ? workoutRef.current : assessmentRef.current)?.focus();
                                    });
                                }}
                                sx={{ mt: 2 }}
                                endIcon={<KeyboardTabIcon />}
                            >
                                {assessmentOpen ? 'Back to Workout' : 'Go to Assessment'}
                            </Button>
                        </Box>}
                    </Box>
                )}
            </Box>
            <Box
                sx={{
                    width: { xs: '100%', md: '75%' },
                    minWidth: 0,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center'
                }}
            >
                {!workoutFull ? (
                    <>
                        <Skeleton
                            variant="rectangular"
                            width="100%"
                            height={200}
                            animation="wave"
                        />
                        <Skeleton
                            variant="rectangular"
                            width="100%"
                            height={500}
                            animation="wave"
                            sx={{ mt: 2 }}
                        />
                    </>
                ) : (
                    <>
                        <Box
                            id="workout-view"
                            role="region"
                            aria-label="Workout details"
                            aria-hidden={assessmentOpen}
                            hidden={assessmentOpen}
                            tabIndex={-1}
                            ref={workoutRef}
                            sx={{ width: '100%' }}
                        >
                            <InfoCard
                                buildId={String(build_id)}
                                buildType={"workout"}
                                data={{ ...workoutFull.workout }}
                            />
                            <WorkoutLabMap workoutFull={workoutFull} />
                            {board && (
                                <ChallengeList workoutId={String(build_id)} board={board} onChanged={refreshBoard} />
                            )}
                        </Box>

                        {hasAssessment && <Box
                            id="assessment-view"
                            role="region"
                            aria-label="Workout assessment"
                            aria-hidden={!assessmentOpen}
                            hidden={!assessmentOpen}
                            tabIndex={-1}
                            ref={assessmentRef}
                            sx={{ width: '100%' }}
                        >
                            <WorkoutAssessment workout={workoutFull.workout} />
                        </Box>}
                    </>
                )}
            </Box>
        </Box>
    );
}

export default StudentWorkout;
