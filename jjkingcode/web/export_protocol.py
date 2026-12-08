"""Deterministically export Web types without importing an app or reading user data.

Run with the project's Python: -m jjkingcode.web.export_protocol [--check].
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from .artifact_protocol import ARTIFACT_RECORD, PREVIEW_RESPONSE, ArtifactPublication, PublicationRequest
from .viz_protocol import VIZ_DOCUMENT
from .file_protocol import FILE_BROWSER_RESPONSE, FILE_IMPORT_REQUEST
from .protocol import CLIENT_MESSAGE, SERVER_EVENT, GatewayCatalogue, GatewayRefreshRequest
from .map_protocol import MAP_PACKET_CREATE, MAP_PACKET_RESPONSE
from .vector_protocol import VECTOR_IMPORT_REQUEST, VECTOR_IMPORT_RESULT
from .gis_protocol import GIS_CONFIG, GIS_PROVIDERS
from .amap_protocol import AMAP_LAUNCH
from .search_protocol import MAP_SEARCH_REQUEST, MAP_SEARCH_RESPONSE
from .speech_protocol import SPEECH_CLIENT_MESSAGE, SPEECH_EVENT
from .upload_protocol import UPLOAD_CREATE, UPLOAD_RESPONSE
from .raster_protocol import RasterInfo, RasterPointInfo, RasterZonalRequest, RasterZonalResult
from .vector_tile_protocol import (
    VectorFieldStats,
    VectorPointInfo,
    VectorSearchResult,
    VectorTileInfo,
)
from .interaction_protocol import InteractionResponse, InteractionView
from .trajectory_protocol import TrajectorySnapshot


def symbol(reference: str) -> str:
    return re.sub(r"[^A-Za-z0-9_$]", "_", reference.rsplit("/", 1)[-1])


def typescript(schema: dict) -> str:
    if "$ref" in schema:
        return symbol(schema["$ref"])
    if "const" in schema:
        return json.dumps(schema["const"], ensure_ascii=False)
    if "enum" in schema:
        return " | ".join(json.dumps(value, ensure_ascii=False) for value in schema["enum"])
    for keyword, separator in (("anyOf", " | "), ("oneOf", " | "), ("allOf", " & ")):
        if keyword in schema:
            return "(" + separator.join(typescript(item) for item in schema[keyword]) + ")"
    kind = schema.get("type")
    if isinstance(kind, list):
        return "(" + " | ".join(typescript({**schema, "type": item}) for item in kind) + ")"
    if kind in {"number", "integer"}:
        return "number"
    if kind in {"string", "boolean", "null"}:
        return kind
    if kind == "array":
        return "Array<" + typescript(schema.get("items", {})) + ">"
    if kind == "object":
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", False)
        if not properties:
            return "Record<string, " + (typescript(additional) if isinstance(additional, dict) else "unknown") + ">"
        required = set(schema.get("required", []))
        fields = [json.dumps(name) + ("" if name in required else "?") + ": " + typescript(value)
                  for name, value in properties.items()]
        if additional is not False:
            fields.append("[key: string]: unknown")
        return "{ " + "; ".join(fields) + " }"
    return "unknown"


def standard_schema(value):
    """Keep standard JSON Schema unions; omit OpenAPI-only discriminator hints."""
    if isinstance(value, dict):
        return {key: standard_schema(item) for key, item in value.items() if key != "discriminator"}
    if isinstance(value, list):
        return [standard_schema(item) for item in value]
    return value


def render_contracts() -> dict[str, str]:
    server = standard_schema(SERVER_EVENT.json_schema(mode="serialization"))
    client = standard_schema(CLIENT_MESSAGE.json_schema(mode="validation"))
    speech_server = standard_schema(SPEECH_EVENT.json_schema(mode="serialization"))
    speech_client = standard_schema(SPEECH_CLIENT_MESSAGE.json_schema(mode="validation"))
    upload_server = standard_schema(UPLOAD_RESPONSE.json_schema(mode="serialization"))
    upload_client = standard_schema(UPLOAD_CREATE.json_schema(mode="validation"))
    file_server = standard_schema(FILE_BROWSER_RESPONSE.json_schema(mode="serialization"))
    file_import = standard_schema(FILE_IMPORT_REQUEST.json_schema(mode="validation"))
    preview_server = standard_schema(PREVIEW_RESPONSE.json_schema(mode="serialization"))
    artifact_server = standard_schema(ARTIFACT_RECORD.json_schema(mode="serialization"))
    publication = standard_schema(ArtifactPublication.model_json_schema(mode="serialization"))
    publication_request = standard_schema(PublicationRequest.model_json_schema(mode="validation"))
    viz = standard_schema(VIZ_DOCUMENT.json_schema(mode="validation"))
    map_create = standard_schema(MAP_PACKET_CREATE.json_schema(mode="validation"))
    map_server = standard_schema(MAP_PACKET_RESPONSE.json_schema(mode="serialization"))
    vector_import = standard_schema(VECTOR_IMPORT_REQUEST.json_schema(mode="validation"))
    vector_result = standard_schema(VECTOR_IMPORT_RESULT.json_schema(mode="serialization"))
    gis_config = standard_schema(GIS_CONFIG.json_schema(mode="validation"))
    gis_providers = standard_schema(GIS_PROVIDERS.json_schema(mode="serialization"))
    map_search_request = standard_schema(MAP_SEARCH_REQUEST.json_schema(mode="validation"))
    amap_launch = standard_schema(AMAP_LAUNCH.json_schema(mode="serialization"))
    map_search_response = standard_schema(MAP_SEARCH_RESPONSE.json_schema(mode="serialization"))
    raster_info = standard_schema(RasterInfo.model_json_schema(mode="serialization"))
    raster_point = standard_schema(RasterPointInfo.model_json_schema(mode="serialization"))
    raster_zonal_request = standard_schema(RasterZonalRequest.model_json_schema(mode="validation"))
    raster_zonal_result = standard_schema(RasterZonalResult.model_json_schema(mode="serialization"))
    vector_tile_info = standard_schema(VectorTileInfo.model_json_schema(mode="serialization"))
    vector_point = standard_schema(VectorPointInfo.model_json_schema(mode="serialization"))
    vector_field_stats = standard_schema(VectorFieldStats.model_json_schema(mode="serialization"))
    vector_search = standard_schema(VectorSearchResult.model_json_schema(mode="serialization"))
    interaction_view = standard_schema(InteractionView.model_json_schema(mode="serialization"))
    interaction_response = standard_schema(InteractionResponse.model_json_schema(mode="validation"))
    gateway_catalogue = standard_schema(GatewayCatalogue.model_json_schema(mode='serialization'))
    gateway_refresh = standard_schema(GatewayRefreshRequest.model_json_schema(mode='validation'))
    trajectory = standard_schema(TrajectorySnapshot.model_json_schema(mode='serialization'))
    definitions = {**trajectory.get('$defs', {}), **publication.get('$defs', {}), **publication_request.get('$defs', {}),
                   **gateway_catalogue.get('$defs', {}), **gateway_refresh.get('$defs', {}),
                   **server.get("$defs", {}), **client.get("$defs", {}),
                   **speech_server.get("$defs", {}), **speech_client.get("$defs", {}),
                   **upload_server.get("$defs", {}), **upload_client.get("$defs", {}),
                   **file_server.get("$defs", {}), **file_import.get("$defs", {}),
                   **viz.get("$defs", {}), **preview_server.get("$defs", {}),
                   **artifact_server.get("$defs", {}), **map_create.get("$defs", {}), **map_server.get("$defs", {}),
                   **vector_import.get("$defs", {}), **vector_result.get("$defs", {}),
                   **gis_config.get("$defs", {}), **gis_providers.get("$defs", {}),
                   **map_search_request.get("$defs", {}), **map_search_response.get("$defs", {}),
                   **raster_info.get("$defs", {}), **raster_point.get("$defs", {}),
                   **raster_zonal_request.get("$defs", {}), **raster_zonal_result.get("$defs", {}),
                   **vector_tile_info.get("$defs", {}), **vector_point.get("$defs", {}),
                   **vector_field_stats.get("$defs", {}), **vector_search.get("$defs", {}),
                   **interaction_view.get("$defs", {}), **interaction_response.get("$defs", {})}
    source = ["// Generated by jjkingcode.web.export_protocol; do not edit by hand."]
    for name, definition in sorted(definitions.items()):
        source.append(f"export type {symbol(name)} = {typescript(definition)};")
    source.extend([
        "export type ServerEvent = " + typescript(server) + ";",
        "export type ClientMessage = " + typescript(client) + ";",
        'export type ClientCommand = Exclude<ClientMessage, { type: "subscribe" }>;',
        "export type SpeechEvent = " + typescript(speech_server) + ";",
        "export type SpeechClientMessage = " + typescript(speech_client) + ";",
        "export type UploadResponse = " + typescript(upload_server) + ";",
        "export type UploadCreate = " + typescript(upload_client) + ";",
        "export type FileBrowserResponse = " + typescript(file_server) + ";",
        "export type FileImportRequest = " + typescript(file_import) + ";",
        "export type PreviewResponse = " + typescript(preview_server) + ";",
        "export type PublishedArtifact = " + typescript(artifact_server) + ";",
        "export type ArtifactPublication = " + typescript(publication) + ";",
        "export type PublicationRequest = " + typescript(publication_request) + ";",
        "export type VizDocument = " + typescript(viz) + ";",
        "export type MapPacketRequest = " + typescript(map_create) + ";",
        "export type MapPacketResponse = " + typescript(map_server) + ";",
        "export type VectorImportRequest = " + typescript(vector_import) + ";",
        "export type VectorImportResult = " + typescript(vector_result) + ";",
        "export type GisProviderConfig = " + typescript(gis_config) + ";",
        "export type GisProviderList = " + typescript(gis_providers) + ";",
        "export type MapSearchRequest = " + typescript(map_search_request) + ";",
        "export type MapSearchResponse = " + typescript(map_search_response) + ";",
        "export type AmapLaunch = " + typescript(amap_launch) + ";",
        "export type RasterInfo = " + typescript(raster_info) + ";",
        "export type RasterPointInfo = " + typescript(raster_point) + ";",
        "export type RasterZonalRequest = " + typescript(raster_zonal_request) + ";",
        "export type RasterZonalResult = " + typescript(raster_zonal_result) + ";",
        "export type VectorPointInfo = " + typescript(vector_point) + ";",
        "export type VectorFieldStats = " + typescript(vector_field_stats) + ";",
        "export type VectorSearchResult = " + typescript(vector_search) + ";",
        "export type GatewayCatalogue = " + typescript(gateway_catalogue) + ";",
        "export type GatewayRefreshRequest = " + typescript(gateway_refresh) + ";",
        "export type InteractionResponse = " + typescript(interaction_response) + ";",
        "export type TrajectorySnapshot = " + typescript(trajectory) + ";",
    ])
    return {
        'trajectory.schema.json': json.dumps({'$schema': 'https://json-schema.org/draft/2020-12/schema', **trajectory}, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        'artifact-publication.schema.json': json.dumps({'$schema': 'https://json-schema.org/draft/2020-12/schema', **publication}, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        'artifact-publication-request.schema.json': json.dumps({'$schema': 'https://json-schema.org/draft/2020-12/schema', **publication_request}, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        'gateway-catalogue.schema.json': json.dumps({'$schema': 'https://json-schema.org/draft/2020-12/schema', **gateway_catalogue}, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        'gateway-refresh.schema.json': json.dumps({'$schema': 'https://json-schema.org/draft/2020-12/schema', **gateway_refresh}, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        "interaction.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **interaction_view},
                                               ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "interaction-response.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **interaction_response},
                                               ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "raster-info.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **raster_info},
                                               ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "raster-point.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **raster_point},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "raster-zonal-result.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **raster_zonal_result},
                                                       ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "vector-tile-info.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **vector_tile_info},
                                                    ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "vector-point.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **vector_point},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "vector-field-stats.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **vector_field_stats},
                                                      ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "vector-search.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **vector_search},
                                                 ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "amap-launch.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **amap_launch},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "map-search-request.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **map_search_request},
                                                        ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "map-search-response.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **map_search_response},
                                                         ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "gis-config.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **gis_config},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "gis-providers.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **gis_providers},
                                                   ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "vector-import.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **vector_import},
                                                   ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "vector-result.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **vector_result},
                                                   ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "map-packet.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **map_server},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "map-create.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **map_create},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "preview.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **preview_server},
                                             ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "viz.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **viz},
                                         ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "protocol.ts": "\n\n".join(source) + "\n",
        "server-event.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **server},
                                               ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "client-message.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **client},
                                                 ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "speech-event.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **speech_server},
                                               ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "speech-client.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **speech_client},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "upload-response.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **upload_server},
                                                  ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "upload-create.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **upload_client},
                                                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "file-browser.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **file_server},
                                               ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "file-import.schema.json": json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", **file_import},
                                              ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    }


def contract_fingerprint() -> str:
    """Hash the canonical generated contract, also embedded by the Vite build."""
    digest = hashlib.sha256()
    for name, content in sorted(render_contracts().items()):
        digest.update(name.encode('utf-8'))
        digest.update(b'\0')
        digest.update(content.encode('utf-8'))
        digest.update(b'\0')
    return digest.hexdigest()


def check_contracts(directory: Path, files: dict[str, str] | None = None) -> list[str]:
    """Check both expected content and retired JSON/TS files in the owned directory."""
    expected = render_contracts() if files is None else files
    mismatches = {name for name, content in expected.items()
                  if not (directory / name).is_file()
                  or (directory / name).read_text(encoding='utf-8') != content}
    actual = {path.name for path in directory.iterdir() if path.suffix in {'.json', '.ts'}} if directory.is_dir() else set()
    return sorted(mismatches | (actual - expected.keys()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(__file__).parent / "frontend/src/generated")
    args = parser.parse_args()
    files = render_contracts()
    if args.check:
        mismatches = check_contracts(args.out, files)
        if mismatches:
            raise SystemExit("Generated protocol is stale: " + ", ".join(mismatches))
    else:
        args.out.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (args.out / name).write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
