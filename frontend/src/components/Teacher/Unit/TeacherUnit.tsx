import {SettingsInputAntenna} from '@mui/icons-material';
import { Box, Button, Skeleton } from '@mui/material';
import React, { useEffect, useState, useRef, useMemo } from 'react';
import { Link, useParams, useNavigate } from "react-router-dom";
import {useAuthContext} from "../../../context/AuthContext";
import {useDigitalTwinEnabled} from "../../../hooks/useDigitalTwinEnabled";
import {usePolling} from "../../../hooks/usePolling";
import { URL_ERROR, URL_TEACHER_CONNECTED_LABS } from "../../../router/urls";
import { UnitFull, UnitRoster } from "../../../services/Unit/unit.model";
import { unitService } from "../../../services/Unit/unit.service";
import { Workout } from "../../../services/Workout/workout.model";
import { WorkoutStates } from "../../../types/AgogeStates";
import { UnitType } from "../../../types/BuildConstants";
import HttpError from "../../Common/Errors/HttpError";
import {InfoCard} from "../../Common/InfoCard/InfoCard";
import TimerBox from "../../Common/Timer";
import UnitBuildIncidents from "./UnitBuildIncidents";
import UnitRubricEditor from "./UnitRubricEditor";
import UnitTable from "./UnitTable";

const TeacherUnit: React.FC = () => {
    const { firebaseUser } = useAuthContext();
    const { build_id } = useParams<{ build_id: string }>();
    const navigate = useNavigate();
    const digitalTwinEnabled = useDigitalTwinEnabled();

    // typically this would have pending set to true, but the global loader is isLoading, so we don't
    // want to trigger that when fetching periodically
    const [unitFull, setUnitFull] = useState<{pending: boolean, value: UnitFull | null}>({pending: false, value: null});
    const [expiresTimestamp, setExpiresTimestamp] = useState<number | null>(null);
    const [isLoading, setIsLoading] = useState(true);
    const [isExpired, setIsExpired] = useState(false);
    const [workoutList, setWorkoutList] = useState<Workout[]>([]);
    const previousWorkoutListLengthRef = useRef(0);
    const [rosterSize, setRosterSize] = useState<UnitRoster | undefined>();


    const handleOptimisticUpdates = (action: string, workouts: string[]): void =>  {
        setWorkoutList((prev) => {
            return prev.map((workout) => {
                const copy = {...workout};
                if (workouts.includes(workout.id)) {
                    copy.state = action;
                }

                return copy;
            });
        });
    }

    function handleError(error: HttpError) {
        if ([404].includes(error.status)) {
            navigate(URL_ERROR, {
                state: {status: error.status, message: error.message || "An error occurred"},
            });
        } else {
            navigate(URL_ERROR, {
                state: {status: 500, message: "Something went wrong!"},
            });
        }
    }

    const fetchData = async (isInitialLoad = false) => {
        if (isInitialLoad) {
            setIsLoading(true)
        } else {
            setUnitFull((prev) =>
                ({...prev, pending: true}));
        }

        const checkExpiration = (fetchedUnitFull: UnitFull) => {
            const expiry = fetchedUnitFull?.workspace_settings?.expires;
            setExpiresTimestamp(Number(expiry) || 0);
            const state = fetchedUnitFull?.state;

            if (expiry) {
                const currentDate = new Date();
                const expiryDate = new Date(Number(expiry) * 1000);
                setIsExpired(expiryDate < currentDate);
            } else {
                setIsExpired([WorkoutStates.EXPIRED, WorkoutStates.DELETED].includes(Number(state)));
            }
        };

        try {
            const fetchedUnitFull = await unitService.get_full(String(build_id));
            setUnitFull({pending: false, value: fetchedUnitFull});
            if (fetchedUnitFull) {
                checkExpiration(fetchedUnitFull);
                setWorkoutList(fetchedUnitFull.workouts || []);
                setRosterSize({ id: String(fetchedUnitFull.id), roster: fetchedUnitFull.roster });
                previousWorkoutListLengthRef.current = fetchedUnitFull.workouts?.length || 0;
            }
        } catch (error) {
            handleError(error as HttpError);
            setUnitFull((prev) => ({...prev, pending: false}));
        } finally {
            if (isInitialLoad) setIsLoading(false);
        }
    }

    useEffect(() => {
        if (firebaseUser.user) {
            fetchData(true)
        } else {
            setIsLoading(false);
        }
    }, [firebaseUser.user, build_id]);

    const memoizedRosterSize = useMemo(() => rosterSize?.roster, [rosterSize]);
    const unit = unitFull.value?.id === build_id ? unitFull.value : null;
    const incidents = unit?.build_incidents ?? [];
    usePolling(fetchData, {
        enabled: !!firebaseUser.user && (!isExpired || incidents.some(incident => incident.status === 'open')),
        interval: 15000,
    });
    const failedWorkoutIds = new Set(incidents.filter(incident => incident.status === 'open' && incident.workout_id)
        .map(incident => incident.workout_id!));
    const sharedBuildFailed = incidents.some(incident => incident.status === 'open' && !incident.workout_id);
    const workoutsNeedNetwork = unit?.unit_type !== UnitType.COMMUNITY
        && (unit?.networks === undefined || Boolean(unit.networks?.length));
    return (
        <Box
            id="homePage"
            sx={{
                height: '100%', width: '100%',
                display: 'flex', flexDirection: { xs: 'column', md: 'row' },
                justifyContent: 'center', alignItems: { xs: 'stretch', md: 'flex-start' },
                minWidth: 0
            }}
        >
            <Box
                sx={{
                    width: { xs: '100%', md: '25%' },
                    minWidth: 0,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    mr: { xs: 0, md: 4 },
                    mb: { xs: 2, md: 0 }
                }}
            >
                {isLoading || !unit ? (
                    <Skeleton
                        variant="rectangular"
                        width="100%"
                        height={150}
                        animation="wave"
                    />
                ) : (
                    <Box sx={{ width: '100%' }}>
                        <TimerBox
                            type="unit"
                            build_id={String(build_id)}
                            expires={expiresTimestamp}
                        />
                        {
                            unit.rubric_support && (
                                <UnitRubricEditor buildId={String(build_id)} isExpired={isExpired} rubricEnabled={unit.rubric_support} />
                            )
                        }
                    </Box>
                )}
            </Box>
            <Box sx={{ width: { xs: '100%', md: '75%' }, minWidth: 0, display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
                {isLoading || !unit ? (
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
                        <UnitBuildIncidents
                            key={build_id}
                            unitId={String(build_id)}
                            unitState={unit.state}
                            workouts={workoutList}
                            incidents={incidents}
                            workoutsNeedNetwork={workoutsNeedNetwork}
                            sharedNeedsNetwork={unit.networks === undefined || Boolean(unit.networks?.length)}
                            onChanged={() => fetchData()}
                        />
                        <InfoCard
                            buildType='unit'
                            buildId={String(build_id)}
                            data={{ ...unit, roster: memoizedRosterSize, join_code: sharedBuildFailed ? null : unit.join_code }}
                            isLoading={isLoading}
                            onRemoteLabSettingsSaved={() => fetchData()}
                        />
                        {digitalTwinEnabled && unit.wireguard_endpoint && !isExpired && (
                            <Button component={Link} variant="outlined" startIcon={<SettingsInputAntenna />}
                                to={{pathname: URL_TEACHER_CONNECTED_LABS,
                                    search: new URLSearchParams({unit: String(build_id)}).toString()}}
                                state={{unitName: unit.summary?.name}} sx={{alignSelf: 'flex-start'}}>
                                Manage digital twin
                            </Button>
                        )}
                        <Box sx={{ mt: 2, width: '100%' }}>
                            <UnitTable
                                buildId={String(build_id)}
                                workouts={workoutList}
                                lms_available={unit.lms_integration !== null}
                                assessmentTest={Boolean(unit.assessment_test_catalog_id)}
                                refreshing={unitFull.pending && !isLoading}
                                isExpired={isExpired}
                                failedWorkoutIds={failedWorkoutIds}
                                sharedBuildFailed={sharedBuildFailed}
                                workoutsNeedNetwork={workoutsNeedNetwork}
                                onActionPerformed={(action, workouts) => handleOptimisticUpdates(action, workouts)}
                            />
                        </Box>
                    </>
                )}
            </Box>
        </Box>
    );
};

export default TeacherUnit;
