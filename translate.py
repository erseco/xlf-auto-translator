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

# Load environment variables
load_dotenv()

# Configure OpenAI
openai.api_key = os.getenv("OPENAI_API_KEY")
BATCH_SIZE = 10  # Number of strings to translate in one API call

def extract_language_from_filename(filename):
    """Extract language code from filename (e.g., messages.es.xlf -> es)"""
    parts = Path(filename).stem.split('.')
    if len(parts) >= 2:
        return parts[-1]
    return None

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

def translate_batch(texts, target_lang, custom_prompt=""):
    """Translate a batch of texts using OpenAI's API"""
    try:
        system_content = "You are a professional translator. Translate the following texts from English to " + target_lang + ". These are UI strings from a web application. Maintain any HTML or formatting tags unchanged. Return only the translations, one per line, maintaining the same order."
        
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

def process_xlf_file(input_file, target_lang=None, inline=False, force=False, custom_prompt=""):
    """Process XLF file and translate untranslated strings"""
    try:
        # Parse XLF file preserving entities and original format
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        tree = ET.parse(input_file, parser=parser)
        root = tree.getroot()
        
        # Make a backup of the original file
        backup_file = f"{input_file}.bak"
        shutil.copy2(input_file, backup_file)
        print(f"Backup created at: {backup_file}")
        
        # Get target language
        if not target_lang:
            target_lang = extract_language_from_filename(input_file)
            if not target_lang:
                raise ValueError("Could not determine target language. Please specify with --language parameter.")
        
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
        
        # Ask for confirmation
        response = input("Do you want to proceed? (y/N): ")
        if response.lower() != 'y':
            print("Operation cancelled.")
            return
        
        # Register the XLIFF namespace
        ns = {'xliff': 'urn:oasis:names:tc:xliff:document:1.2'}
        
        # Collect strings to translate
        trans_units = []
        source_texts = []
        
        for trans_unit in root.findall(".//xliff:trans-unit", namespaces=ns):
            source = trans_unit.find('xliff:source', namespaces=ns)
            if source is not None and source.text:
                # Keep original text with HTML entities in resname and source
                resname = trans_unit.get('resname')
                source_text = source.text
                # Convert HTML entities to real tags only for translation, keeping originals intact
                translation_text = source_text if source_text else ""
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
            
            translations = translate_batch(batch_texts, target_lang, custom_prompt)
            if translations:
                for unit, translation in zip(batch_units, translations):
                    ns = {'xliff': 'urn:oasis:names:tc:xliff:document:1.2'}
                    target = unit.find('xliff:target', namespaces=ns)
                    if target is None:
                        target = ET.SubElement(unit, '{urn:oasis:names:tc:xliff:document:1.2}target')
                    # Only update if target is empty or force flag is set
                    if not target.text or target.text.isspace() or force:
                        # Check if the original target had CDATA
                        original_had_cdata = False
                        if target.text and target.text.startswith('<![CDATA[') and target.text.endswith(']]>'):
                            original_had_cdata = True
                        
                        # Preserve CDATA if it was there originally or if special chars are present
                        if original_had_cdata or '<' in translation or '>' in translation or '&' in translation:
                            target.text = f'<![CDATA[{translation[1:]}]]>'  # Remove the ~ prefix
                        else:
                            target.text = translation
            
            # Small delay to avoid rate limits
            time.sleep(0.5)
        
        # Save the result
        if inline:
            output_file = input_file
        else:
            output_file = f"{os.path.splitext(input_file)[0]}_translated.xlf"
        
        # Register namespace prefix
        ET.register_namespace('', 'urn:oasis:names:tc:xliff:document:1.2')
        
        # Write the file preserving original format exactly
        def write_with_cdata(elem, file, encoding='utf-8'):
            # First, read the original file to preserve exact formatting
            with open(input_file, 'r', encoding=encoding) as original:
                original_content = original.read()
            
            # Function to extract the exact original format of an attribute
            def get_original_attr_format(tag_id, attr_name):
                # Look for the tag with this ID in the original content
                if tag_id:
                    tag_pattern = f'id="{tag_id}"'
                    if tag_pattern in original_content:
                        # Find the attribute in this tag
                        tag_start = original_content.find(tag_pattern)
                        tag_end = original_content.find('>', tag_start)
                        tag_content = original_content[tag_start:tag_end]
                        
                        # Extract the exact attribute format
                        attr_start = tag_content.find(f'{attr_name}=')
                        if attr_start != -1:
                            # Find the quote character used (single or double)
                            quote_char = tag_content[attr_start + len(attr_name) + 1]
                            attr_end = tag_content.find(quote_char, attr_start + len(attr_name) + 2)
                            return tag_content[attr_start:attr_end+1]
                return None
            
            def format_element(el):
                result = []
                tag = el.tag.split('}')[-1]  # Remove namespace
                
                # Start tag with attributes
                attrs = []
                # Add xmlns attribute for root element
                if tag == 'xliff':
                    attrs.append('xmlns="urn:oasis:names:tc:xliff:document:1.2"')
                
                # Add other attributes, preserving original format exactly
                for k, v in sorted(el.attrib.items()):
                    if k != 'xmlns':  # Skip xmlns as it's already handled
                        # For resname attribute, try to preserve original format
                        if k == 'resname' and 'id' in el.attrib:
                            original_format = get_original_attr_format(el.attrib.get('id'), 'resname')
                            if original_format:
                                attrs.append(original_format)
                                continue
                        
                        # For other attributes or if original format not found
                        attrs.append(f'{k}="{v}"')
                
                attrs_str = ' ' + ' '.join(attrs) if attrs else ''
                result.append(f'<{tag}{attrs_str}>')
                
                # Handle text content
                if el.text:
                    if el.tag.endswith('target'):
                        # For target elements, preserve CDATA exactly as it was
                        text = el.text
                        if text.startswith('<![CDATA[') and text.endswith(']]>'):
                            result.append(text)
                        elif '<' in text or '>' in text or '&' in text:
                            # Check if this target had CDATA in the original
                            if el.getparent() is not None and 'id' in el.getparent().attrib:
                                parent_id = el.getparent().attrib['id']
                                target_pattern = f'id="{parent_id}".*?<target><!\[CDATA\['
                                if re.search(target_pattern, original_content, re.DOTALL):
                                    result.append(f'<![CDATA[{text}]]>')
                                else:
                                    result.append(text)
                            else:
                                result.append(f'<![CDATA[{text}]]>')
                        else:
                            result.append(text)
                    elif el.tag.endswith('source'):
                        # For source elements, preserve exactly as is
                        result.append(el.text)
                    else:
                        # For other elements, preserve text as is
                        result.append(el.text)
                
                # Process children
                for child in el:
                    result.extend(format_element(child))
                    if child.tail:
                        result.append(child.tail)
                
                # End tag
                result.append(f'</{tag}>')
                return result
            
            # Write XML declaration
            file.write(f'<?xml version="1.0" encoding="utf-8"?>\n'.encode(encoding))
            
            # Add necessary imports
            import re
            
            # Write formatted content with minimal spacing
            content = ''.join(format_element(elem))
            file.write(content.encode(encoding))

        with open(output_file, 'wb') as f:
            write_with_cdata(root, f)
        print(f"Translations saved to: {output_file}")
            
    except Exception as e:
        print(f"Error processing file: {e}")
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description="Translate untranslated strings in XLF files using OpenAI API")
    parser.add_argument("input_file", help="Path to the XLF file to translate")
    parser.add_argument("--language", "-l", help="Target language (e.g., es, fr, de). If not provided, will try to detect from filename")
    parser.add_argument("--inline", "-i", action="store_true", help="Edit file in-place instead of creating a new file")
    parser.add_argument("--force", "-f", action="store_true", help="Force translation of all strings, even if already translated")
    parser.add_argument("--prompt", "-p", help="Custom text to add to the translation prompt (e.g., 'Use formal language')")
    args = parser.parse_args()

    if not os.path.exists(args.input_file):
        print(f"Error: File {args.input_file} not found")
        sys.exit(1)

    if not args.input_file.lower().endswith('.xlf'):
        print("Error: Input file must be an XLF file")
        sys.exit(1)

    process_xlf_file(args.input_file, args.language, args.inline, args.force, args.prompt)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nTranslation interrupted by user.")
        sys.exit(0)
