"""Send menu labels as well as step IDs, including after frontend cache updates."""
from .translations import _translations, flow_language


def _steps(resource, section):
    """Steps of a translation section: 'config', 'options' or ('config_subentries', <type>)."""
    for key in (section,) if isinstance(section, str) else section:
        resource = resource.get(key, {})
    return resource.get('step', {})


def _labels(language,section,step,options):
    english=_steps(_translations('en'),section)
    translated=_steps(_translations(language),section)
    fallback=english.get(step,{}).get('menu_options',{})
    labels=translated.get(step,{}).get('menu_options',{})
    return {key:labels.get(key) or fallback.get(key) or translated.get(key,{}).get('title')
            or english.get(key,{}).get('title') or key for key in options}


async def show_menu(flow,section,step,options,placeholders=None):
    language=flow_language(flow)
    labels=await flow.hass.async_add_executor_job(_labels,language,section,step,tuple(options))
    if isinstance(options,dict): labels.update({key:value for key,value in options.items() if value is not None})
    return flow.async_show_menu(step_id=step,menu_options=labels,description_placeholders=placeholders)
