import argparse
import os
import sys
from pathlib import Path
import xml.etree.ElementTree as ET
from dotenv import load_dotenv
import openai
from tqdm import tqdm
import time
import shutil
import re as _re
import html

# Load environment variables
load_dotenv()

# Configure OpenAI
openai.api_key = os.getenv("OPENAI_API_KEY")
BATCH_SIZE = 10  # Number of strings to translate in one API call

# XML standard entities that should NOT be replaced
_XML_ENTITIES = {'amp', 'lt', 'gt', 'quot', 'apos'}

def _resolve_html_entities(text):
    """Replace HTML named entities (e.g. &percnt;) with numeric equivalents for XML compatibility."""
    def _replace(m):
        name = m.group(1)
        if name in _XML_ENTITIES:
            return m.group(0)  # Keep XML built-in entities
        # Try to resolve via html module
        resolved = html.unescape(f'&{name};')
        if resolved != f'&{name};':
            # Convert to numeric entity for XML compatibility
            return ''.join(f'&#{ord(c)};' for c in resolved)
        return m.group(0)  # Unknown entity, leave as-is
    return _re.sub(r'&([a-zA-Z][a-zA-Z0-9]*);', _replace, text)

def _parse_xlf(filepath):
    """Parse an XLF file, resolving HTML entities for XML parser compatibility."""
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()
    content = _resolve_html_entities(content)
    return ET.ElementTree(ET.fromstring(content))

def extract_language_from_filename(filename):
    """Extract language code from filename (e.g., messages.es.xlf -> es)"""
    parts = Path(filename).stem.split('.')
    if len(parts) >= 2:
        return parts[-1]
    return None

def load_reference_file(reference_file):
    """Load a reference XLF file and return a dict of {resname: translated_text}"""
    ns = {'xliff': 'urn:oasis:names:tc:xliff:document:1.2'}
    tree = _parse_xlf(reference_file)
    root = tree.getroot()

    ref_dict = {}
    for trans_unit in root.findall(".//xliff:trans-unit", namespaces=ns):
        resname = trans_unit.get('resname')
        target = trans_unit.find('xliff:target', namespaces=ns)
        if resname and target is not None and target.text and not target.text.isspace():
            ref_dict[resname] = target.text
    return ref_dict

def analyze_strings(tree):
    """Analyze strings in XLF file and return statistics"""
    total = 0
    untranslated = 0
    translated = 0
    
    # Register the XLIFF namespace
    ns = {'xliff': 'urn:oasis:names:tc:xliff:document:1.2'}
    
    for trans_unit in tree.findall(".//xliff:trans-unit", namespaces=ns):
        resname = trans_unit.get('resname')
        if resname:
            total += 1
            target = trans_unit.find('xliff:target', namespaces=ns)
            if target is None or not target.text or target.text.isspace():
                untranslated += 1
            else:
                translated += 1
            
    return {
        'total': total,
        'untranslated': untranslated,
        'translated': translated
    }

def translate_batch(texts, target_lang, custom_prompt="", source_lang="English"):
    """Translate a batch of texts using OpenAI's API"""
    try:
        system_content = "You are a professional translator. Translate the following texts from " + source_lang + " to " + target_lang + ". These are UI strings from a web application. Maintain any HTML or formatting tags unchanged. Return only the translations, one per line, maintaining the same order."
        
        # Add custom prompt if provided
        if custom_prompt:
            system_content += " " + custom_prompt
            
        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": "\n".join(texts)}
        ]
        
        response = openai.chat.completions.create(
            model="gpt-4.1-nano",
            messages=messages,
            temperature=0.3
        )
        
        translations = response.choices[0].message.content.strip().split('\n')
        # Add the tilde prefix to indicate machine translation
        translations = ["~" + translation for translation in translations]
        return translations
    except Exception as e:
        print(f"Translation error: {e}")
        return None

def process_xlf_file(input_file, target_lang=None, inline=False, force=False, custom_prompt="", reference_file=None, auto_yes=False):
    """Process XLF file and translate untranslated strings"""
    try:
        # Make a backup of the original file
        backup_file = f"{input_file}.bak"
        shutil.copy2(input_file, backup_file)
        print(f"Backup created at: {backup_file}")
        
        # Get target language
        if not target_lang:
            target_lang = extract_language_from_filename(input_file)
            if not target_lang:
                raise ValueError("Could not determine target language. Please specify with --language parameter.")
        
        # Parse XLF file with HTML entity support
        tree = _parse_xlf(input_file)
        root = tree.getroot()
        
        # Analyze strings
        stats = analyze_strings(tree)
        print(f"\nFile analysis:")
        print(f"Total strings: {stats['total']}")
        print(f"Translated: {stats['translated']}")
        print(f"Untranslated: {stats['untranslated']}")
        
        if stats['untranslated'] == 0 and not force:
            print("\nNo untranslated strings found. Use --force to translate all strings.")
            return
        
        strings_to_translate = stats['total'] if force else stats['untranslated']
        print(f"\nWill translate {strings_to_translate} strings with '~' prefix")
        print(f"Target language: {target_lang}")
        
        # Load reference file if provided
        ref_dict = None
        source_lang = "English"
        if reference_file:
            ref_dict = load_reference_file(reference_file)
            ref_lang = extract_language_from_filename(reference_file)
            print(f"Reference file loaded: {len(ref_dict)} translated strings from {ref_lang}")
            source_lang = "Spanish"  # Reference is Spanish

        # Ask for confirmation
        if not auto_yes:
            response = input("Do you want to proceed? (y/N): ")
            if response.lower() != 'y':
                print("Operation cancelled.")
                return

        # Register the XLIFF namespace
        ns = {'xliff': 'urn:oasis:names:tc:xliff:document:1.2'}

        # Read the original file content
        with open(input_file, 'r', encoding='utf-8') as f:
            original_content = f.read()

        # Collect strings to translate
        trans_units = []
        source_texts = []

        for trans_unit in root.findall(".//xliff:trans-unit", namespaces=ns):
            resname = trans_unit.get('resname')
            source = trans_unit.find('xliff:source', namespaces=ns)
            if source is not None and source.text:
                # Keep original text with HTML entities in resname and source
                source_text = source.text
                # Convert HTML entities to real tags only for translation, keeping originals intact
                translation_text = source_text if source_text else ""

                # If using reference, get text from reference file instead
                if ref_dict is not None:
                    if resname not in ref_dict:
                        continue  # Skip if not translated in reference
                    translation_text = ref_dict[resname]

                if force:
                    trans_units.append(trans_unit)
                    source_texts.append(translation_text)
                else:
                    target = trans_unit.find('xliff:target', namespaces=ns)
                    if target is None or not target.text or target.text.isspace():
                        trans_units.append(trans_unit)
                        source_texts.append(translation_text)
        
        # Translate in batches
        for i in tqdm(range(0, len(source_texts), BATCH_SIZE)):
            batch_texts = source_texts[i:i + BATCH_SIZE]
            batch_units = trans_units[i:i + BATCH_SIZE]
            
            translations = translate_batch(batch_texts, target_lang, custom_prompt, source_lang)
            if translations:
                for unit, translation in zip(batch_units, translations):
                    ns = {'xliff': 'urn:oasis:names:tc:xliff:document:1.2'}
                    target = unit.find('xliff:target', namespaces=ns)
                    if target is None:
                        target = ET.SubElement(unit, '{urn:oasis:names:tc:xliff:document:1.2}target')
                    
                    # Only update the text content, not the element itself
                    # Keep the ~ prefix for machine translations
                    translation_text = translation
                    
                    # Store the translation in the element's text attribute
                    # We'll handle CDATA and formatting when writing the file
                    target.text = translation_text
            
            # Small delay to avoid rate limits
            time.sleep(0.5)
        
        # Save the result
        if inline:
            output_file = input_file
        else:
            output_file = f"{os.path.splitext(input_file)[0]}_translated.xlf"
        
        # Create a new file with the exact same format as the original
        import re
        
        # Create a modified version of the content
        modified_content = original_content

        # Process each trans-unit that was translated
        for unit in trans_units:
            unit_id = unit.get('id')
            if unit_id:
                target = unit.find('xliff:target', namespaces=ns)
                if target is not None and target.text:
                    # Find the trans-unit in the original content
                    pattern = re.compile(f'<trans-unit[^>]*id="{unit_id}".*?</trans-unit>', re.DOTALL)
                    match = pattern.search(modified_content)
                    
                    if match:
                        original_unit = match.group(0)
                        
                        # Check if the original unit had a target element
                        target_pattern = re.compile(r'<target>(.*?)</target>', re.DOTALL)
                        target_match = target_pattern.search(original_unit)
                        
                        # Check if the original unit had a target with CDATA
                        cdata_pattern = re.compile(r'<target><!\[CDATA\[(.*?)\]\]></target>', re.DOTALL)
                        cdata_match = cdata_pattern.search(original_unit)
                        
                        translation_text = target.text
                        
                        if cdata_match:
                            # Original had CDATA, preserve it
                            new_target = f'<target><![CDATA[{translation_text}]]></target>'
                            modified_unit = original_unit.replace(cdata_match.group(0), new_target)
                        elif target_match:
                            # Original had a target without CDATA
                            new_target = f'<target>{translation_text}</target>'
                            modified_unit = original_unit.replace(target_match.group(0), new_target)
                        else:
                            # No target found, need to add one after source
                            source_pattern = re.compile(r'(<source>.*?</source>)', re.DOTALL)
                            source_match = source_pattern.search(original_unit)
                            
                            if source_match:
                                # Check if we need CDATA
                                if '<' in translation_text or '>' in translation_text or '&' in translation_text:
                                    new_target = f'{source_match.group(1)}\n        <target><![CDATA[{translation_text}]]></target>'
                                else:
                                    new_target = f'{source_match.group(1)}\n        <target>{translation_text}</target>'
                                
                                modified_unit = original_unit.replace(source_match.group(1), new_target)
                            else:
                                # Can't find source, skip this unit
                                continue
                        
                        # Replace the original unit with the modified one
                        modified_content = modified_content.replace(original_unit, modified_unit)
        
        # Write the modified content to the output file
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(modified_content)
            
        print(f"Translations saved to: {output_file}")
            
    except Exception as e:
        print(f"Error processing file: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description="Translate untranslated strings in XLF files using OpenAI API")
    parser.add_argument("input_file", help="Path to the XLF file to translate")
    parser.add_argument("--language", "-l", help="Target language (e.g., es, fr, de). If not provided, will try to detect from filename")
    parser.add_argument("--inline", "-i", action="store_true", help="Edit file in-place instead of creating a new file")
    parser.add_argument("--force", "-f", action="store_true", help="Force translation of all strings, even if already translated")
    parser.add_argument("--prompt", "-p", help="Custom text to add to the translation prompt (e.g., 'Use formal language')")
    parser.add_argument("--reference", "-r", help="Reference XLF file to use as translation source (e.g., messages.es.xlf)")
    parser.add_argument("--yes", "-y", action="store_true", help="Skip confirmation prompt")
    args = parser.parse_args()

    if not os.path.exists(args.input_file):
        print(f"Error: File {args.input_file} not found")
        sys.exit(1)

    if not args.input_file.lower().endswith('.xlf'):
        print("Error: Input file must be an XLF file")
        sys.exit(1)

    if args.reference and not os.path.exists(args.reference):
        print(f"Error: Reference file {args.reference} not found")
        sys.exit(1)

    process_xlf_file(args.input_file, args.language, args.inline, args.force, args.prompt, args.reference, args.yes)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nTranslation interrupted by user.")
        sys.exit(0)
