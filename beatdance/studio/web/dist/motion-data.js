export function localDate(value) {
    return [value.getFullYear(), String(value.getMonth() + 1).padStart(2, "0"),
        String(value.getDate()).padStart(2, "0")].join("-");
}
export function navigationBack(parameters) {
    const back = parameters.get("back");
    return back && /^\/(?:records|rhythms)(?:\?[^#\\]*)?$/.test(back) ? back : "/records";
}
