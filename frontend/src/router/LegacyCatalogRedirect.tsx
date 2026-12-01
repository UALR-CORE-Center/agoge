import {Navigate, useLocation} from "react-router-dom";
import {URL_TEACHER_CATALOG, URL_TEACHER_LEGACY_SPECIFICATIONS} from "./urls";

export default function LegacyCatalogRedirect() {
    const {pathname, search, hash} = useLocation();
    const suffix = pathname.slice(URL_TEACHER_LEGACY_SPECIFICATIONS.length);
    return <Navigate to={{pathname: `${URL_TEACHER_CATALOG}${suffix}`, search, hash}} replace />;
}
