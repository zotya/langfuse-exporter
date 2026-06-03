#!/usr/bin/env python3
"""
Langfuse Export Tool
====================
A standalone Python script to export traces, inputs (questions), outputs (answers), 
and evaluation feedbacks (scores) from a remote Langfuse instance.

Handles:
- Authentication via environment variables (LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST).
- Timeframe filters (e.g. 24h, 7d, 30d relative periods or custom ISO 8601 date ranges).
- User ID filters (single or comma-separated list).
- Intelligent extraction of the question and answer text from nested trace objects and generations.
- Bulk API queries with cursor/page pagination for high-performance retrieval.
- Multi-format exports (CSV, JSON, JSONL) with pivoted evaluation scores.
"""

import os
import sys
import json
import csv
import argparse
import datetime
import requests

# Set high CSV field size limit to prevent crashes on large inputs/outputs
csv.field_size_limit(sys.maxsize)

def parse_date(date_str):
    """
    Intelligently parses standard date formats and ISO 8601 strings.
    """
    if not date_str:
        return None
    # Try common string formats
    for fmt in ["%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"]:
        try:
            dt = datetime.datetime.strptime(date_str, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt
        except ValueError:
            pass
    
    # Try fromisoformat (standard Python)
    try:
        dt = datetime.datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except ValueError:
        pass
        
    raise argparse.ArgumentTypeError(
        f"Could not parse date format: '{date_str}'. Please use YYYY-MM-DD or standard ISO 8601 (YYYY-MM-DDTHH:MM:SSZ)."
    )

def get_time_range(period, from_str, to_str):
    """
    Calculates start and end timestamps in ISO 8601 UTC format.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    start_dt = None
    end_dt = now

    if from_str:
        start_dt = parse_date(from_str)
        if to_str:
            end_dt = parse_date(to_str)
    elif period and period.lower() != "all":
        period_clean = period.lower().strip()
        if period_clean.endswith("h"):
            try:
                hours = int(period_clean[:-1])
                start_dt = now - datetime.timedelta(hours=hours)
            except ValueError:
                raise ValueError(f"Invalid period format: '{period}'")
        elif period_clean.endswith("d"):
            try:
                days = int(period_clean[:-1])
                start_dt = now - datetime.timedelta(days=days)
            except ValueError:
                raise ValueError(f"Invalid period format: '{period}'")
        else:
            raise ValueError(f"Unsupported period format: '{period}'. Use e.g. '24h', '7d', '30d', or 'all'.")

    start_iso = start_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if start_dt else None
    end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if start_dt else None
    
    return start_iso, end_iso

def fetch_all_items(url, params, auth, endpoint_name="items"):
    """
    Fetches all pages of data from a Langfuse endpoint, handling both 
    cursor-based and page-offset-based pagination.
    """
    items = []
    current_params = params.copy() if params else {}
    
    if "limit" not in current_params:
        current_params["limit"] = 100
        
    page = 1
    cursor = None
    
    while True:
        if cursor:
            current_params["cursor"] = cursor
            current_params.pop("page", None)  # Remove page offset when cursor is active
        elif "page" in current_params or cursor is None:
            current_params["page"] = page
            
        sys.stdout.write(f"\rFetching {endpoint_name}... Page/Cursor iteration {page} (Fetched: {len(items)})")
        sys.stdout.flush()
        
        try:
            response = requests.get(url, params=current_params, auth=auth, timeout=30)
            response.raise_for_status()
        except Exception as e:
            if hasattr(e, 'response') and e.response is not None:
                print(f"\n❌ Error during request to {url}: {e} - Response Body: {e.response.text}")
            else:
                print(f"\n❌ Error during request to {url}: {e}")
            raise
            
        data = response.json()
        page_items = data.get("data", [])
        if not page_items:
            break
            
        items.extend(page_items)
        meta = data.get("meta", {})
        
        # Check for cursor pagination
        next_cursor = meta.get("cursor")
        if next_cursor:
            cursor = next_cursor
        else:
            total_items = meta.get("totalItems")
            if total_items is not None and len(items) >= total_items:
                break
            page += 1
            if len(page_items) < current_params.get("limit", 100):
                break
                
    print(f"\n✅ Finished fetching {endpoint_name}. Total retrieved: {len(items)}")
    return items

def find_output_text(obj):
    """
    Recursively scans a dictionary or list looking for items with 'type' == 'output_text'
    and extracts their 'text', 'content', or 'value' field.
    """
    if isinstance(obj, dict):
        if obj.get("type") == "output_text":
            for k in ["text", "content", "value"]:
                if k in obj and isinstance(obj[k], str):
                    return obj[k].strip()
        # Recurse into dictionary values
        for val in obj.values():
            if isinstance(val, (dict, list)):
                res = find_output_text(val)
                if res is not None:
                    return res
    elif isinstance(obj, list):
        # Look for direct match in list items first
        for item in obj:
            if isinstance(item, dict) and item.get("type") == "output_text":
                for k in ["text", "content", "value"]:
                    if k in item and isinstance(item[k], str):
                        return item[k].strip()
        # Recurse into list items
        for item in obj:
            if isinstance(item, (dict, list)):
                res = find_output_text(item)
                if res is not None:
                    return res
    return None

def extract_text(value):
    """
    Intelligently extracts the primary text content from a field.
    Handles strings, JSON strings, nested dicts, and chat histories.
    """
    if value is None:
        return ""
        
    # Attempt to pre-parse string as JSON if it looks like a dict/list
    if isinstance(value, str):
        val_str = value.strip()
        if (val_str.startswith("{") and val_str.endswith("}")) or (val_str.startswith("[") and val_str.endswith("]")):
            try:
                value = json.loads(val_str)
            except Exception:
                pass

    # If it is a string now (or was not parsed as JSON), return it directly
    if isinstance(value, str):
        return value.strip()
        
    # 1. Scan recursively for type == "output_text" first
    custom_val = find_output_text(value)
    if custom_val is not None:
        return custom_val
    
    # 2. Dictionary fallback search
    if isinstance(value, dict):
        clarification = value.get("clarification")
        if isinstance(clarification, dict) and "clarification_question" in clarification:
            val = clarification["clarification_question"]
            if isinstance(val, str) and val.strip():
                return val.strip()
                
        for key in ["text", "input", "output", "query", "response", "answer", "question", "prompt", "message", "completion", "content"]:
            if key in value and isinstance(value[key], str):
                return value[key].strip()
        # Fallback to serialized JSON string
        return json.dumps(value, ensure_ascii=False)
        
    # 3. List fallback search
    if isinstance(value, list):
        if not value:
            return ""
            
        # Chat histories fallback
        if all(isinstance(item, dict) for item in value):
            # Extract content from the last message containing content/text
            for item in reversed(value):
                for key in ["content", "text", "message"]:
                    if key in item:
                        val = item[key]
                        if isinstance(val, str):
                            return val.strip()
                        elif val is not None:
                            return json.dumps(val, ensure_ascii=False)
        # Fallback to serialized JSON string
        return json.dumps(value, ensure_ascii=False)
        
    return str(value)

def process_exports(traces, generations, scores):
    """
    Stitches traces, nested generations, and scores together in-memory.
    Intelligently extracts questions and answers.
    """
    # Group generations by traceId
    generations_by_trace = {}
    for gen in generations:
        trace_id = gen.get("traceId")
        if trace_id:
            generations_by_trace.setdefault(trace_id, []).append(gen)
            
    # Group scores by traceId
    scores_by_trace = {}
    unique_score_names = set()
    for s in scores:
        trace_id = s.get("traceId")
        score_name = s.get("name")
        if trace_id and score_name:
            if "feedback" not in score_name.lower():
                continue
            unique_score_names.add(score_name)
            trace_scores = scores_by_trace.setdefault(trace_id, {})
            # Overwrite with newer score if present
            trace_scores[score_name] = {
                "value": s.get("value"),
                "stringValue": s.get("stringValue"),
                "comment": s.get("comment"),
                "dataType": s.get("dataType")
            }
            
    processed_records = []
    
    print(f"Stitching {len(traces)} traces with evaluations...")
    for trace in traces:
        trace_id = trace.get("id")
        trace_name = trace.get("name", "")
        
        if trace_name == "litellm-acompletion" or trace_name.startswith("Question:"):
            continue
                
        # 1. Answer extraction
        # Try trace output
        answer = extract_text(trace.get("output"))
        
        # Fallback: check nested generations associated with the trace
        # (Since some integrations don't set top-level trace output)
        trace_generations = generations_by_trace.get(trace_id, [])
        if not answer or answer in ["{}", "[]"]:
            if trace_generations:
                # Sort generations by start time to get the latest model call
                def get_gen_time(g):
                    return g.get("startTime") or g.get("createdAt") or ""
                trace_generations.sort(key=get_gen_time)
                
                # Check from the latest generation backwards
                for gen in reversed(trace_generations):
                    gen_output = extract_text(gen.get("output"))
                    if gen_output and gen_output not in ["{}", "[]"]:
                        answer = gen_output
                        break
                        
        # 2. Dynamic pivoted scores
        trace_scores_map = scores_by_trace.get(trace_id, {})
        flattened_scores = {}
        for score_name in unique_score_names:
            score_data = trace_scores_map.get(score_name, {})
            # Choose numeric value or categorical stringValue
            val = score_data.get("value")
            if val is None:
                val = score_data.get("stringValue", "")
            
            flattened_scores[f"score_{score_name}_value"] = val
            flattened_scores[f"score_{score_name}_comment"] = score_data.get("comment", "")
            
        record = {
            "timestamp": trace.get("timestamp"),
            "user_id": trace.get("userId", ""),
            "session_id": trace.get("sessionId", ""),
            "name": trace_name,
            "answer": answer,
            **flattened_scores,
            # Embed raw data for JSON formats
            "scores": trace_scores_map,
            "raw_trace": trace,
            "raw_generations": trace_generations
        }
        processed_records.append(record)
        
    return processed_records, sorted(list(unique_score_names))

def write_csv(records, score_names, base_filename):
    filename = f"{base_filename}.csv"
    
    # Establish header structure
    headers = [
        "timestamp", 
        "user_id", 
        "session_id", 
        "name", 
        "answer"
    ]
    for score_name in score_names:
        headers.append(f"score_{score_name}_value")
        headers.append(f"score_{score_name}_comment")
        
    print(f"Writing CSV export to {filename}...")
    with open(filename, "w", newline="", encoding="utf-8", errors="ignore") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for r in records:
            row = []
            for h in headers:
                # Retrieve the key, converting None/missing values to empty strings
                val = r.get(h, "")
                row.append(str(val) if val is not None else "")
            writer.writerow(row)
    print(f"✅ CSV Export written: {len(records)} rows.")

def write_json(records, base_filename):
    filename = f"{base_filename}.json"
    print(f"Writing JSON export to {filename}...")
    with open(filename, "w", encoding="utf-8", errors="ignore") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)
    print(f"✅ JSON Export written.")

def write_jsonl(records, base_filename):
    filename = f"{base_filename}.jsonl"
    print(f"Writing JSONL export to {filename}...")
    with open(filename, "w", encoding="utf-8", errors="ignore") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"✅ JSONL Export written.")

def main():
    parser = argparse.ArgumentParser(
        description="Fetch Langfuse traces, inputs, outputs, and scores and save them to CSV, JSON, or JSONL."
    )
    
    # Time Filters
    time_group = parser.add_mutually_exclusive_group()
    time_group.add_argument(
        "--period", 
        help="Relative period to export (e.g. '24h', '7d', '30d', or 'all')."
    )
    parser.add_argument(
        "--from", 
        dest="from_date", 
        help="Start date/time for filtering (YYYY-MM-DD or ISO 8601 timestamp)."
    )
    parser.add_argument(
        "--to", 
        dest="to_date", 
        help="End date/time for filtering (YYYY-MM-DD or ISO 8601 timestamp)."
    )
    
    # User Filters
    parser.add_argument(
        "--user-ids", 
        help="Filter exports by specific user IDs (comma-separated list)."
    )
    
    # Formats and Output Naming
    parser.add_argument(
        "--formats", 
        help="Output formats as a comma-separated list (e.g. 'csv', 'csv,jsonl')."
    )
    parser.add_argument(
        "-o", "--output", 
        help="Base filename for the export (will append .csv, .json, or .jsonl)."
    )
    
    # Configuration File
    parser.add_argument(
        "-c", "--config",
        help="Path to a JSON configuration file containing export parameters."
    )
    
    args = parser.parse_args()
    
    # Load config file if provided
    config_data = {}
    if args.config:
        try:
            with open(args.config, "r", encoding="utf-8") as f:
                config_data = json.load(f)
            print(f"✅ Loaded configuration from '{args.config}'")
        except Exception as e:
            print(f"❌ Error loading config file '{args.config}': {e}", file=sys.stderr)
            sys.exit(1)
            
    # Resolve credentials (environment variables take precedence over config file)
    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY") or config_data.get("public_key") or config_data.get("LANGFUSE_PUBLIC_KEY")
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY") or config_data.get("secret_key") or config_data.get("LANGFUSE_SECRET_KEY")
    host = os.environ.get("LANGFUSE_HOST") or config_data.get("host") or config_data.get("LANGFUSE_HOST") or "https://cloud.langfuse.com"
    host = host.rstrip("/")
    
    if not public_key or not secret_key:
        print("❌ Error: Missing API keys.", file=sys.stderr)
        print("Please set your credentials in the environment or in your configuration file.", file=sys.stderr)
        print("  - Shell environment variables: LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY", file=sys.stderr)
        print("  - Configuration JSON file keys: 'public_key', 'secret_key'", file=sys.stderr)
        sys.exit(1)
        
    auth = (public_key, secret_key)
    
    # Resolve parameters: CLI overrides Config, which overrides Defaults
    from_date = args.from_date or config_data.get("from_date") or config_data.get("from")
    to_date = args.to_date or config_data.get("to_date") or config_data.get("to")
    period = args.period or config_data.get("period")
    
    # Enforce mutual exclusivity of period and from_date
    if from_date and period:
        period = None  # Specific date range overrides relative period
        
    if not from_date and not period:
        period = "7d"  # Default fallback
        
    user_ids = args.user_ids or config_data.get("user_ids") or config_data.get("userIds")
    formats = args.formats or config_data.get("formats") or "csv"
    output = args.output or config_data.get("output") or "langfuse_export"
    
    # Resolve timeframe
    try:
        from_iso, to_iso = get_time_range(period, from_date, to_date)
    except ValueError as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        sys.exit(1)
        
    print("--- Langfuse Export Configuration ---")
    print(f"Host:       {host}")
    print(f"Period:     From: {from_iso or 'Beginning of time'} -> To: {to_iso or 'Present'}")
    if user_ids:
        print(f"User IDs:   {user_ids}")
    else:
        print("User IDs:   All Users")
    print(f"Formats:    {formats}")
    print(f"Output BaseName: {output}")
    print("--------------------------------------")
    
    # Fetch Traces (Optionally querying sequentially if multiple user IDs are supplied)
    traces_url = f"{host}/api/public/traces"
    traces = []
    
    user_id_list = [uid.strip() for uid in user_ids.split(",")] if user_ids else [None]
    
    for user_id in user_id_list:
        trace_params = {}
        if from_iso:
            trace_params["fromTimestamp"] = from_iso
        if to_iso:
            trace_params["toTimestamp"] = to_iso
        if user_id:
            trace_params["userId"] = user_id
            
        label = f"traces for user '{user_id}'" if user_id else "all traces"
        try:
            fetched_traces = fetch_all_items(traces_url, trace_params, auth, endpoint_name=label)
            traces.extend(fetched_traces)
        except Exception as e:
            print(f"❌ Aborted due to error fetching traces: {e}")
            sys.exit(1)
            
    # Deduplicate traces in case there's overlap
    seen_traces = set()
    deduped_traces = []
    for t in traces:
        if t["id"] not in seen_traces:
            seen_traces.add(t["id"])
            deduped_traces.append(t)
    traces = deduped_traces
    
    if not traces:
        print("⚠️ No traces found matching your filter criteria. Export empty.")
        sys.exit(0)
        
    # Fetch Generations (v2 Observations API)
    generations_url = f"{host}/api/public/v2/observations"
    gen_params = {"type": "generation"}
    if from_iso:
        gen_params["fromStartTime"] = from_iso
    if to_iso:
        gen_params["toStartTime"] = to_iso
        
    generations = []
    
    # Estimate total generations in the timeframe first
    try:
        print("\nChecking number of generations in the period...")
        test_params = gen_params.copy()
        test_params["limit"] = 1
        
        # Try v2 first to get the count
        try:
            res = requests.get(generations_url, params=test_params, auth=auth, timeout=10)
            res.raise_for_status()
            total_gens = res.json().get("meta", {}).get("totalItems", 0)
            use_v2 = True
        except Exception:
            # Fall back to checking v1 count
            generations_v1_url = f"{host}/api/public/observations"
            v1_test_params = test_params.copy()
            v1_test_params["type"] = "GENERATION"
            res = requests.get(generations_v1_url, params=v1_test_params, auth=auth, timeout=10)
            res.raise_for_status()
            total_gens = res.json().get("meta", {}).get("totalItems", 0)
            use_v2 = False
            
        print(f"Total generations in timeframe: {total_gens}")
        
        # If total generations is small (e.g. <= 1000), fetch them all in bulk
        if total_gens <= 1000:
            if use_v2:
                generations = fetch_all_items(generations_url, gen_params, auth, endpoint_name="generations (v2 bulk)")
            else:
                v1_gen_params = gen_params.copy()
                v1_gen_params["type"] = "GENERATION"
                generations = fetch_all_items(generations_v1_url, v1_gen_params, auth, endpoint_name="generations (v1 bulk)")
        else:
            print("Timeframe contains many generations. Skipping bulk fetch to prevent high API load.")
    except Exception as e:
        print(f"⚠️ Could not estimate generation count: {e}. Skipping bulk fetch.")
        
    # Targeted fallback: fetch generations individually only for traces missing their output
    # (or if we retrieved no bulk generations but have traces that might need them)
    traces_needing_generations = [t["id"] for t in traces if not t.get("output") or t.get("output") in ["{}", "[]"]]
    if not generations and traces_needing_generations:
        print(f"Fetching targeted generations for {len(traces_needing_generations)} traces with empty outputs...")
        for i, tid in enumerate(traces_needing_generations):
            sys.stdout.write(f"\rFetching generation details for trace {i+1}/{len(traces_needing_generations)}")
            sys.stdout.flush()
            try:
                # Try v2 first
                url = f"{host}/api/public/v2/observations"
                params = {"type": "generation", "traceId": tid, "limit": 10}
                res = requests.get(url, params=params, auth=auth, timeout=10)
                if res.status_code == 404:
                    # Fall back to v1
                    url = f"{host}/api/public/observations"
                    params = {"type": "GENERATION", "traceId": tid, "limit": 10}
                    res = requests.get(url, params=params, auth=auth, timeout=10)
                res.raise_for_status()
                gens = res.json().get("data", [])
                generations.extend(gens)
            except Exception:
                pass
        print(f"\n✅ Finished fetching targeted generations. Retrieved {len(generations)} items.")
        
    # Fetch Scores (v2 Scores API)
    scores_url = f"{host}/api/public/v2/scores"
    score_params = {}
    if from_iso:
        score_params["fromTimestamp"] = from_iso
    if to_iso:
        score_params["toTimestamp"] = to_iso
        
    try:
        scores = fetch_all_items(scores_url, score_params, auth, endpoint_name="scores")
    except Exception as e:
        print(f"⚠️ Warning: Could not fetch scores ({e}). Exporting without score feedbacks.")
        scores = []
        
    # Process & Stitch
    records, score_names = process_exports(traces, generations, scores)
    
    # Save requested formats
    requested_formats = [f.strip().lower() for f in formats.split(",")]
    
    if "csv" in requested_formats:
        write_csv(records, score_names, output)
    if "json" in requested_formats:
        write_json(records, output)
    if "jsonl" in requested_formats:
        write_jsonl(records, output)
        
    print("\n🎉 Export completed successfully!")
 
if __name__ == "__main__":
    main()
