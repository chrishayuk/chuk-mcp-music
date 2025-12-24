#!/usr/bin/env python3
"""
Example: LLM-Driven Music Composition Workflow.

This demonstrates how an LLM uses the MCP tools to compose music.
The LLM makes all the creative decisions based on a user prompt.

Usage:
    # Create a .env file with your API key:
    # OPENAI_API_KEY=your-key-here

    # Run the example
    python examples/llm_workflow.py

    # Or with a custom prompt
    python examples/llm_workflow.py "upbeat pop track, 16 bars, happy and bright"

Requirements:
    pip install openai python-dotenv
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

# Load environment variables from .env file
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass  # dotenv not installed, will use environment variables directly

try:
    from openai import OpenAI
except ImportError:
    print("Error: openai package not installed")
    print("Run: pip install openai python-dotenv")
    sys.exit(1)

from chuk_mcp_music.arrangement import ArrangementManager
from chuk_mcp_music.compiler import ArrangementCompiler
from chuk_mcp_music.compiler.midi import score_ir_to_midi
from chuk_mcp_music.compiler.score_ir import ScoreIR
from chuk_mcp_music.models.arrangement import LayerRole, PatternRef
from chuk_mcp_music.patterns import PatternRegistry
from chuk_mcp_music.styles import StyleLoader


class MusicComposer:
    """Handles LLM-driven music composition using MCP tools."""

    def __init__(self, project_dir: Path, output_dir: Path):
        self.project_dir = project_dir
        self.output_dir = output_dir
        self.output_dir.mkdir(exist_ok=True)

        # Initialize components
        library_path = Path(__file__).parent.parent / "src/chuk_mcp_music/patterns/library"
        styles_path = Path(__file__).parent.parent / "src/chuk_mcp_music/styles/library"

        self.manager = ArrangementManager(project_dir)
        self.registry = PatternRegistry(library_path=library_path)
        self.style_loader = StyleLoader(
            library_path=styles_path, project_path=project_dir / "styles"
        )
        self.compiler = ArrangementCompiler(self.registry)

        # Track current arrangement
        self.current_arrangement = None
        self.arrangement_name = None

    def get_tools(self) -> list[dict]:
        """Define the tools available to the LLM (OpenAI format)."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_styles",
                    "description": "List available music styles with their tempo ranges and key preferences. Call this first to understand what styles are available.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_patterns",
                    "description": "List available patterns for a specific role. Returns pattern IDs (like 'drums/four-on-floor') and their variants. Use ONLY the exact pattern ID when adding layers - do NOT append variant names to the ID.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "role": {
                                "type": "string",
                                "enum": ["drums", "bass", "harmony", "melody", "fx"],
                                "description": "The layer role to list patterns for",
                            }
                        },
                        "required": ["role"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "create_arrangement",
                    "description": "Create a new music arrangement. This is the first step after deciding on style.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": "A short name for the track (use hyphens, no spaces)",
                            },
                            "key": {
                                "type": "string",
                                "description": "Musical key. Use minor keys (D_minor, A_minor) for dark/sad, major keys (C_major, G_major) for bright/happy",
                            },
                            "tempo": {
                                "type": "integer",
                                "description": "Tempo in BPM. Slower (60-90) for ambient/chill, medium (90-120) for pop/rock, faster (120-140) for dance/electronic",
                            },
                            "style": {
                                "type": "string",
                                "description": "Style name from list_styles (e.g., melodic-techno, ambient, cinematic)",
                            },
                        },
                        "required": ["name", "key", "tempo"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "add_section",
                    "description": "Add a section to the arrangement. Sections define the song structure.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": "Section name (e.g., intro, verse, chorus, bridge, drop, outro)",
                            },
                            "bars": {
                                "type": "integer",
                                "description": "Number of bars (typically 4, 8, 16, or 32)",
                            },
                            "energy": {
                                "type": "string",
                                "enum": ["lowest", "low", "medium", "high", "highest"],
                                "description": "Energy level for this section",
                            },
                        },
                        "required": ["name", "bars", "energy"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "add_layer_with_pattern",
                    "description": "Add a layer (instrument track) with a pattern. Call this for each instrument you want.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "layer_name": {
                                "type": "string",
                                "description": "Name for this layer (e.g., drums, bass, pads)",
                            },
                            "role": {
                                "type": "string",
                                "enum": ["drums", "bass", "harmony", "melody", "fx"],
                                "description": "The role/type of this layer",
                            },
                            "pattern_id": {
                                "type": "string",
                                "description": "EXACT pattern ID from list_patterns. Use format 'role/name' like 'drums/four-on-floor' or 'bass/root-pulse'. Do NOT include variant names in the ID.",
                            },
                            "sections": {
                                "type": "object",
                                "description": "Map of section name to whether this layer plays (true) or is silent (false)",
                                "additionalProperties": {"type": "boolean"},
                            },
                        },
                        "required": ["layer_name", "role", "pattern_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "set_chord_progression",
                    "description": "Set the chord progression for the track. Use Roman numerals.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "progression": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Chord progression as Roman numerals. For minor: i, ii, III, iv, v, VI, VII. For major: I, ii, iii, IV, V, vi, vii",
                            }
                        },
                        "required": ["progression"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "compile_and_export",
                    "description": "Compile the arrangement to MIDI files. Call this when done adding all sections and layers.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
        ]

    async def execute_tool(self, name: str, input_data: dict) -> str:
        """Execute a tool and return the result."""
        if name == "list_styles":
            styles = self.style_loader.list_styles()
            result = []
            for s in styles:
                result.append(
                    {
                        "name": s.name,
                        "description": s.description,
                        "tempo_range": f"{s.tempo_range[0]}-{s.tempo_range[1]} BPM",
                        "key_preference": s.key_preference.value,
                    }
                )
            return json.dumps({"styles": result})

        elif name == "list_patterns":
            role_str = input_data["role"]
            role_map = {
                "drums": LayerRole.DRUMS,
                "bass": LayerRole.BASS,
                "harmony": LayerRole.HARMONY,
                "melody": LayerRole.MELODY,
                "fx": LayerRole.FX,
            }
            role = role_map.get(role_str)
            patterns = self.registry.list_patterns(role=role)
            result = []
            for p in patterns:
                result.append(
                    {
                        "id": f"{role_str}/{p.name}",
                        "name": p.name,
                        "description": p.description,
                        "variants": p.variants,
                    }
                )
            return json.dumps({"patterns": result})

        elif name == "create_arrangement":
            self.arrangement_name = input_data["name"]
            self.current_arrangement = await self.manager.create(
                name=input_data["name"],
                key=input_data["key"],
                tempo=input_data["tempo"],
                style=input_data.get("style"),
            )
            return json.dumps(
                {
                    "status": "success",
                    "message": f"Created arrangement '{input_data['name']}' in {input_data['key']} at {input_data['tempo']} BPM",
                }
            )

        elif name == "add_section":
            if not self.current_arrangement:
                return json.dumps({"status": "error", "message": "No arrangement created yet"})
            self.current_arrangement.add_section(
                name=input_data["name"],
                bars=input_data["bars"],
                energy=input_data.get("energy"),
            )
            return json.dumps(
                {
                    "status": "success",
                    "message": f"Added section '{input_data['name']}' ({input_data['bars']} bars, {input_data.get('energy', 'medium')} energy)",
                }
            )

        elif name == "add_layer_with_pattern":
            if not self.current_arrangement:
                return json.dumps({"status": "error", "message": "No arrangement created yet"})

            role_map = {
                "drums": LayerRole.DRUMS,
                "bass": LayerRole.BASS,
                "harmony": LayerRole.HARMONY,
                "melody": LayerRole.MELODY,
                "fx": LayerRole.FX,
            }
            role = role_map[input_data["role"]]
            channel = 9 if role == LayerRole.DRUMS else len(self.current_arrangement.layers)

            layer_name = input_data["layer_name"]
            self.current_arrangement.add_layer(layer_name, role, channel=channel)
            self.current_arrangement.layers[layer_name].patterns["main"] = PatternRef(
                ref=input_data["pattern_id"]
            )

            # Set arrangement for each section
            # If sections not provided, play in all sections by default
            sections_input = input_data.get("sections", {})
            arrangement_map = {}
            for section in self.current_arrangement.sections:
                if section.name in sections_input:
                    arrangement_map[section.name] = "main" if sections_input[section.name] else None
                else:
                    # Default to playing in all sections if not specified
                    arrangement_map[section.name] = "main"
            self.current_arrangement.layers[layer_name].arrangement = arrangement_map

            return json.dumps(
                {
                    "status": "success",
                    "message": f"Added layer '{layer_name}' with pattern '{input_data['pattern_id']}'",
                }
            )

        elif name == "set_chord_progression":
            if not self.current_arrangement:
                return json.dumps({"status": "error", "message": "No arrangement created yet"})
            self.current_arrangement.harmony.default_progression = input_data["progression"]
            return json.dumps(
                {
                    "status": "success",
                    "message": f"Set progression: {' - '.join(input_data['progression'])}",
                }
            )

        elif name == "compile_and_export":
            if not self.current_arrangement:
                return json.dumps({"status": "error", "message": "No arrangement created yet"})

            # Compile
            result = self.compiler.compile(self.current_arrangement)

            # Save main MIDI
            main_path = self.output_dir / f"{self.arrangement_name}.mid"
            result.midi_file.save(str(main_path))

            # Save Score IR
            ir_path = self.output_dir / f"{self.arrangement_name}_ir.json"
            with open(ir_path, "w") as f:
                json.dump(result.score_ir.to_dict(), f, indent=2)

            # Generate stems
            stems = []
            for layer_name in self.current_arrangement.layers:
                layer_notes = [n for n in result.score_ir.notes if n.source_layer == layer_name]
                if layer_notes:
                    stem_ir = ScoreIR(
                        schema=result.score_ir.schema,
                        name=f"{self.arrangement_name}_{layer_name}",
                        key=result.score_ir.key,
                        tempo=result.score_ir.tempo,
                        time_signature=result.score_ir.time_signature,
                        ticks_per_beat=result.score_ir.ticks_per_beat,
                        total_ticks=result.score_ir.total_ticks,
                        total_bars=result.score_ir.total_bars,
                        notes=layer_notes,
                        sections=result.score_ir.sections,
                    ).canonicalize()

                    stem_midi = score_ir_to_midi(stem_ir)
                    stem_path = self.output_dir / f"{self.arrangement_name}_{layer_name}.mid"
                    stem_midi.save(str(stem_path))
                    stems.append(f"{layer_name}: {len(layer_notes)} notes")

            summary = result.score_ir.summary()
            return json.dumps(
                {
                    "status": "success",
                    "files": {
                        "main": str(main_path),
                        "score_ir": str(ir_path),
                        "stems": stems,
                    },
                    "stats": {
                        "total_bars": result.total_bars,
                        "total_notes": result.total_events,
                        "layers": summary["layers"],
                    },
                }
            )

        return json.dumps({"status": "error", "message": f"Unknown tool: {name}"})


async def compose_with_llm(user_prompt: str, output_dir: Path) -> None:
    """Use an LLM to compose music based on a user prompt."""
    print("=" * 60)
    print("LLM Music Composition")
    print("=" * 60)
    print()
    print(f'User: "{user_prompt}"')
    print()

    # Check for API key
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("Error: OPENAI_API_KEY environment variable not set")
        print("Add to your .env file: OPENAI_API_KEY=your-key-here")
        sys.exit(1)

    client = OpenAI(api_key=api_key)

    with tempfile.TemporaryDirectory() as tmpdir:
        composer = MusicComposer(Path(tmpdir), output_dir)
        tools = composer.get_tools()

        messages = [
            {
                "role": "system",
                "content": """You are a music composer. Use the available tools to create music tracks.

Follow this workflow:
1. First, list available styles to pick one that fits the mood
2. List patterns for each role (drums, bass, harmony) to see your options
3. Create an arrangement with appropriate key and tempo
4. Add sections to define the structure (intro, verse, chorus, etc.)
5. Add layers with patterns for drums, bass, and harmony
6. Set a chord progression that fits the mood
7. Compile and export the final MIDI files

Think about what key, tempo, and patterns best match the requested mood. Make creative choices!""",
            },
            {"role": "user", "content": user_prompt},
        ]

        print("LLM is composing...")
        print("-" * 40)

        # Agentic loop - keep going until LLM stops calling tools
        while True:
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=messages,
                tools=tools,
                tool_choice="auto",
            )

            message = response.choices[0].message

            # Print any text content
            if message.content:
                print(f"\n{message.content}")

            # Check if there are tool calls
            if not message.tool_calls:
                # No more tool calls, we're done
                break

            # Add assistant message to history
            messages.append(message)

            # Process each tool call
            for tool_call in message.tool_calls:
                function_name = tool_call.function.name
                function_args = json.loads(tool_call.function.arguments)

                print(f"\n[Tool: {function_name}]")
                if function_args:
                    # Pretty print the input, but compact
                    input_str = json.dumps(function_args, separators=(",", ":"))
                    if len(input_str) > 80:
                        input_str = json.dumps(function_args, indent=2)
                    print(f"  Input: {input_str}")

                # Execute the tool
                result = await composer.execute_tool(function_name, function_args)
                result_data = json.loads(result)

                # Print result summary
                if "status" in result_data:
                    if result_data["status"] == "success":
                        if "message" in result_data:
                            print(f"  ✓ {result_data['message']}")
                        elif "files" in result_data:
                            print(f"  ✓ Exported {result_data['stats']['total_notes']} notes")
                    else:
                        print(f"  ✗ {result_data.get('message', 'Error')}")
                elif "styles" in result_data:
                    print(f"  ✓ Found {len(result_data['styles'])} styles")
                elif "patterns" in result_data:
                    print(f"  ✓ Found {len(result_data['patterns'])} patterns")

                # Add tool result to messages
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": result,
                    }
                )

            # Check if we should stop
            if response.choices[0].finish_reason == "stop":
                break

        print()
        print("=" * 60)
        print("Composition complete!")
        print(f"Output files are in: {output_dir}")
        print("=" * 60)


async def main() -> None:
    """Main entry point."""
    # Default prompt or use command line argument
    if len(sys.argv) > 1:
        user_prompt = " ".join(sys.argv[1:])
    else:
        user_prompt = "Create a melodic techno track, 32 bars, dark and driving"

    output_dir = Path(__file__).parent / "output"
    await compose_with_llm(user_prompt, output_dir)


if __name__ == "__main__":
    asyncio.run(main())
