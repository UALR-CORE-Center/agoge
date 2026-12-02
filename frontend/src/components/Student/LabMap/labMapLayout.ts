import type {WorkoutTopology, WorkoutTopologyEdge, WorkoutTopologyNode} from "../../../services/Workout/workout.model";

const CARD_WIDTH = 177;
const CARD_HEIGHT = 65;
const CARD_GAP = 21;
const ROW_SPACING = 112;
const GROUP_PADDING = 24;
const GROUP_TOP = 22;
const FIRST_ROW = 105;
const GROUP_GAP = 68;
const GROUPS = ["cloud", "physical"] as const;
const RANKS = ["server", "subnet", "gateway"] as const;

interface Point { x: number; y: number }
interface MapCard extends Point { node: WorkoutTopologyNode; width: number; height: number }
interface MapGroup extends Point { id: WorkoutTopologyNode["group"]; width: number; height: number }
interface MapLink extends WorkoutTopologyEdge { points: string; label?: Point }

const cardCenterX = (card: MapCard) => card.x + card.width / 2;
const cardCenterY = (card: MapCard) => card.y + card.height / 2;
const coordinates = (points: Array<[number, number]>) => points.map(point => point.join(",")).join(" ");

function mapLink(edge: WorkoutTopologyEdge, source: MapCard, target: MapCard, bridgeX: number): MapLink {
    if (edge.kind === "wireguard" && source.node.group !== target.node.group) {
        const [left, right] = source.x < target.x ? [source, target] : [target, source];
        const leftY = cardCenterY(left);
        const rightY = cardCenterY(right);
        return {...edge, points: coordinates([[left.x + left.width, leftY], [bridgeX, leftY], [bridgeX, rightY], [right.x, rightY]]),
            label: {x: bridgeX, y: leftY}};
    }
    if (source.y === target.y) {
        const below = source.y + CARD_HEIGHT + 20;
        return {...edge, points: coordinates([[cardCenterX(source), source.y + source.height], [cardCenterX(source), below],
            [cardCenterX(target), below], [cardCenterX(target), target.y + target.height]])};
    }
    const [top, bottom] = source.y < target.y ? [source, target] : [target, source];
    const upperX = cardCenterX(top);
    const lowerX = cardCenterX(bottom);
    const centerY = top.y + top.height + Math.min(23, (bottom.y - top.y - top.height) / 2);
    return {...edge, points: coordinates([[upperX, top.y + top.height], [upperX, centerY], [lowerX, centerY], [lowerX, bottom.y]])};
}

export function layoutLabMap(topology: WorkoutTopology) {
    const uniqueNodes = [...new Map(topology.nodes.map(node => [node.id, node])).values()];
    const grouped = GROUPS.map(id => ({id, ranks: RANKS.map(kind => uniqueNodes.filter(node => node.group === id && node.kind === kind))}))
        .filter(group => group.ranks.some(rank => rank.length > 0));
    const biggestRank = Math.max(0, ...grouped.flatMap(group => group.ranks.map(rank => rank.length)));
    const columns = Math.max(2, Math.min(4, Math.ceil(Math.sqrt(biggestRank))));
    const groupWidth = GROUP_PADDING * 2 + columns * CARD_WIDTH + (columns - 1) * CARD_GAP;
    const rankRows = RANKS.map((_, index) => Math.max(0, ...grouped.map(group => Math.ceil(group.ranks[index].length / columns))));
    const totalRows = rankRows.reduce((sum, rows) => sum + rows, 0);
    const groupHeight = FIRST_ROW - GROUP_TOP + Math.max(0, totalRows - 1) * ROW_SPACING + CARD_HEIGHT + 38;
    const width = GROUP_TOP * 2 + grouped.length * groupWidth + Math.max(0, grouped.length - 1) * GROUP_GAP;
    const height = GROUP_TOP * 2 + groupHeight;
    const cards: MapCard[] = [];
    const groups: MapGroup[] = grouped.map((group, groupIndex) => {
        const x = GROUP_TOP + groupIndex * (groupWidth + GROUP_GAP);
        let y = FIRST_ROW;
        group.ranks.forEach((rank, rankIndex) => {
            for (let index = 0; index < rank.length; index += columns) {
                const row = rank.slice(index, index + columns);
                const rowWidth = row.length * CARD_WIDTH + (row.length - 1) * CARD_GAP;
                const rowX = x + (groupWidth - rowWidth) / 2;
                row.forEach((node, columnIndex) => {
                    cards.push({node, x: rowX + columnIndex * (CARD_WIDTH + CARD_GAP),
                        y: y + index / columns * ROW_SPACING, width: CARD_WIDTH, height: CARD_HEIGHT});
                });
            }
            y += rankRows[rankIndex] * ROW_SPACING;
        });
        return {id: group.id, x, y: GROUP_TOP, width: groupWidth, height: groupHeight};
    });
    const byId = new Map(cards.map(card => [card.node.id, card]));
    const bridgeX = groups.length > 1 ? (groups[0].x + groups[0].width + groups[1].x) / 2 : width / 2;
    const edgeKeys = new Set<string>();
    const links = topology.edges.flatMap(edge => {
        const [source, target] = [byId.get(edge.source), byId.get(edge.target)];
        if (!source || !target || edge.source === edge.target) return [];
        const key = JSON.stringify([edge.kind, ...[edge.source, edge.target].sort()]);
        if (edgeKeys.has(key)) return [];
        edgeKeys.add(key);
        return [mapLink(edge, source, target, bridgeX)];
    });
    return {width, height, cards, groups, links};
}
