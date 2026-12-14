/** "Add lineage" on a saved lineage hands its id to the Create lineage tab (read once when that tab opens). */
let pending = "";
export const requestAdd = (lineageId: string) => { pending = lineageId; };
export const takeAdd = () => { const x = pending; pending = ""; return x; };
